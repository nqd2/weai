"""Async LocalShellService supporting Windows PowerShell/cmd, POSIX, timeouts, and process-tree kill."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.plugins.execution.policy import (
    ExecutionPolicyError,
    LocalHostConfig,
    effective_policy,
    resolve_confined_path,
)
from harness.seams.execution import BackgroundProcess, ExecutionPolicy, ShellResult, ShellService

_BG_TAIL_MAX_CHARS = 16_000
_SHELL_META_RE = re.compile(r'[;&|`$><\n\r]')


def extract_command_head(command: str | Sequence[str]) -> str:
    """Extract normalized executable name while rejecting shell metacharacters."""
    if isinstance(command, str):
        if _SHELL_META_RE.search(command):
            raise ExecutionPolicyError('Shell metacharacters are not allowed with allowlisted commands')
        parts = shlex.split(command, posix=(sys.platform != 'win32'))
        return Path(parts[0]).name.lower() if parts else ''
    if not command:
        raise ValueError('command must be non-empty')
    return Path(command[0]).name.lower()


def enforce_shell_policy(command: str | Sequence[str], policy: ExecutionPolicy) -> None:
    """Verify command complies with read-only and allowed_commands policy."""
    if policy.mode == 'read-only':
        if not policy.allowed_commands:
            raise ExecutionPolicyError('Shell execution is disabled in read-only mode')
        head = extract_command_head(command)
        allowed = {item.lower() for item in policy.allowed_commands}
        if head not in allowed:
            raise ExecutionPolicyError(f'Command {head!r} is not in read-only allowed_commands')
        return
    if policy.allowed_commands:
        head = extract_command_head(command)
        allowed = {item.lower() for item in policy.allowed_commands}
        if head not in allowed:
            raise ExecutionPolicyError(f'Command {head!r} is not in allowed_commands')


def resolve_shell_cwd(policy: ExecutionPolicy, cwd: str | None) -> Path:
    """Resolve working directory for shell execution under sandbox policy."""
    root_real = Path(os.path.realpath(policy.root))
    if not root_real.exists():
        raise FileNotFoundError(f'Workspace root does not exist: {policy.root}')
    if cwd is None or cwd == '.':
        return root_real
    if policy.mode == 'full':
        candidate = Path(cwd) if Path(cwd).is_absolute() else (root_real / cwd)
        resolved = Path(os.path.realpath(candidate))
        if not resolved.is_dir():
            raise NotADirectoryError(f'Working directory does not exist: {cwd}')
        return resolved
    _, resolved, rel = resolve_confined_path(root_real, cwd, forbidden_patterns=(), check_forbidden=False)
    if not resolved.is_dir():
        raise NotADirectoryError(f'Working directory does not exist: {rel}')
    return resolved


def windows_shell_argv(command: str, windows_shell: str) -> list[str]:
    """Build PowerShell or cmd.exe invocation argv on Windows."""
    if windows_shell == 'cmd':
        comspec = os.environ.get('COMSPEC', 'cmd.exe')
        return [comspec, '/d', '/s', '/c', command]
    exe = shutil.which('powershell.exe') or shutil.which('pwsh')
    if exe is None:
        comspec = os.environ.get('COMSPEC', 'cmd.exe')
        return [comspec, '/d', '/s', '/c', command]
    return [exe, '-NoProfile', '-NonInteractive', '-Command', command]


async def spawn_subprocess(
    command: str | Sequence[str],
    cwd: Path,
    windows_shell: str,
) -> asyncio.subprocess.Process:
    """Spawn a subprocess in a new process group/session for clean tree termination."""
    kwargs: dict[str, Any] = {
        'cwd': str(cwd),
        'stdout': asyncio.subprocess.PIPE,
        'stderr': asyncio.subprocess.PIPE,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        argv = windows_shell_argv(command, windows_shell) if isinstance(command, str) else list(command)
        return await asyncio.create_subprocess_exec(*argv, **kwargs)
    kwargs['start_new_session'] = True
    if isinstance(command, str):
        return await asyncio.create_subprocess_shell(command, **kwargs)
    return await asyncio.create_subprocess_exec(*command, **kwargs)


def kill_process_tree_sync(proc: asyncio.subprocess.Process) -> None:
    """Terminate subprocess and its entire child tree on Windows or POSIX."""
    if proc.returncode is not None:
        return
    if sys.platform == 'win32':
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
                creationflags=creationflags,
            )
        except Exception:
            pass
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except Exception:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Kill process tree and wait briefly to reap exit status."""
    kill_process_tree_sync(proc)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except (TimeoutError, ProcessLookupError):
        pass


async def read_bounded_stream(stream: asyncio.StreamReader | None, max_bytes: int) -> str:
    """Read subprocess stream up to max_bytes while draining remaining output."""
    if stream is None:
        return ''
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        remaining = max_bytes - total
        if remaining > 0:
            chunks.append(chunk[:remaining])
            total += min(len(chunk), remaining)
    return b''.join(chunks).decode('utf-8', errors='replace')


@dataclass(slots=True)
class _TrackedProcess:
    process_id: str
    command: str
    proc: asyncio.subprocess.Process
    stdout_lines: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    stderr_lines: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    status: str = 'running'
    tasks: list[asyncio.Task[None]] = field(default_factory=list)

    def snapshot(self) -> BackgroundProcess:
        if self.status == 'running' and self.proc.returncode is not None:
            self.status = 'exited'
        stdout_tail = ''.join(self.stdout_lines)[-_BG_TAIL_MAX_CHARS:]
        stderr_tail = ''.join(self.stderr_lines)[-_BG_TAIL_MAX_CHARS:]
        return BackgroundProcess(
            process_id=self.process_id,
            command=self.command,
            pid=self.proc.pid,
            status=self.status,  # type: ignore[arg-type]
            exit_code=self.proc.returncode,
            stdout_tail=stdout_tail,
            stderr_tail=stderr_tail,
        )


async def pump_tail(stream: asyncio.StreamReader | None, buf: deque[str]) -> None:
    """Continuously drain stream output into a bounded tail deque."""
    if stream is None:
        return
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        buf.append(chunk.decode('utf-8', errors='replace'))


class LocalShellService:
    """Async ShellService supporting Windows PowerShell/cmd, POSIX, timeouts, and process-tree kill."""

    def __init__(self, config: LocalHostConfig) -> None:
        self._config = config
        self._processes: dict[str, _TrackedProcess] = {}

    async def exec(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> ShellResult:
        """Execute a command to completion within timeout and sandbox policy."""
        eff = effective_policy(self._config, policy)
        enforce_shell_policy(command, eff)
        work_dir = resolve_shell_cwd(eff, cwd)

        start = time.monotonic()
        proc = await spawn_subprocess(command, work_dir, self._config.windows_shell)
        stdout_task = asyncio.create_task(read_bounded_stream(proc.stdout, self._config.max_output_bytes))
        stderr_task = asyncio.create_task(read_bounded_stream(proc.stderr, self._config.max_output_bytes))
        timed_out = False
        try:
            async with asyncio.timeout(eff.timeout_s):
                exit_code = await proc.wait()
        except TimeoutError:
            timed_out = True
            await kill_and_reap(proc)
            exit_code = proc.returncode if proc.returncode is not None else -1
        except asyncio.CancelledError:
            await kill_and_reap(proc)
            stdout_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            raise

        stdout_text, stderr_text = await asyncio.gather(stdout_task, stderr_task)
        duration_ms = int((time.monotonic() - start) * 1000)
        return ShellResult(
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
            timed_out=timed_out,
            duration_ms=duration_ms,
        )

    async def spawn_background(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> BackgroundProcess:
        """Spawn a tracked background process within sandbox policy."""
        eff = effective_policy(self._config, policy)
        enforce_shell_policy(command, eff)
        work_dir = resolve_shell_cwd(eff, cwd)
        proc = await spawn_subprocess(command, work_dir, self._config.windows_shell)
        process_id = uuid.uuid4().hex[:12]
        cmd_str = command if isinstance(command, str) else ' '.join(command)
        tracked = _TrackedProcess(process_id=process_id, command=cmd_str, proc=proc)
        tracked.tasks = [
            asyncio.create_task(pump_tail(proc.stdout, tracked.stdout_lines)),
            asyncio.create_task(pump_tail(proc.stderr, tracked.stderr_lines)),
        ]
        self._processes[process_id] = tracked
        return tracked.snapshot()

    async def poll_background(self, process_id: str) -> BackgroundProcess:
        """Poll status and recent output of a tracked background process."""
        tracked = self._processes.get(process_id)
        if tracked is None:
            raise KeyError(f'Unknown background process_id: {process_id!r}')
        await asyncio.sleep(0)
        return tracked.snapshot()

    async def kill_background(self, process_id: str) -> BackgroundProcess:
        """Terminate a tracked background process and its process tree."""
        tracked = self._processes.get(process_id)
        if tracked is None:
            raise KeyError(f'Unknown background process_id: {process_id!r}')
        if tracked.proc.returncode is None:
            await kill_and_reap(tracked.proc)
            tracked.status = 'killed'
        elif tracked.status == 'running':
            tracked.status = 'exited'
        await asyncio.gather(*tracked.tasks, return_exceptions=True)
        return tracked.snapshot()

    async def shutdown(self) -> None:
        """Terminate all tracked background processes during scope disposal."""
        for process_id in list(self._processes):
            try:
                await self.kill_background(process_id)
            except Exception:
                pass


assert isinstance(LocalShellService(LocalHostConfig()), ShellService)
