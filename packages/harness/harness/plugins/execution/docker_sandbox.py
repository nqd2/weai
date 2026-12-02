"""Docker sandbox HTTP client implementing FilesystemService and ShellService."""

from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import fnmatch
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

import httpx

from harness.seams.execution import (
    FILESYSTEM_SERVICE,
    SHELL_SERVICE,
    BackgroundProcess,
    DirEntry,
    ExecutionMode,
    ExecutionPolicy,
    FileStat,
    FilesystemService,
    GrepMatch,
    ShellResult,
    ShellService,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

SANDBOX_TOKEN_HEADER = 'X-Agent-Runtime-Sandbox-Token'


class SandboxTransportError(RuntimeError):
    """Raised when the isolated sandbox HTTP service returns an error or transport failure."""

    def __init__(self, message: str, *, status_code: int | None = None, uncertain: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.uncertain = uncertain


@dataclass(frozen=True, slots=True)
class DockerSandboxConfig:
    """Configuration for DockerSandboxExecutionPlugin."""

    base_url: str = 'http://127.0.0.1:8765'
    token: str = ''
    workspace_id: str = ''
    mode: ExecutionMode = 'workspace-write'
    timeout_s: float = 30.0
    allow_network: bool = False
    allowed_commands: tuple[str, ...] = ()
    client: httpx.AsyncClient | None = None


def _resolve_config(config: Any) -> DockerSandboxConfig:
    if config is None:
        return DockerSandboxConfig()
    if isinstance(config, DockerSandboxConfig):
        return config
    if isinstance(config, Mapping):
        return DockerSandboxConfig(
            base_url=str(config.get('base_url', 'http://127.0.0.1:8765')),
            token=str(config.get('token', '')),
            workspace_id=str(config.get('workspace_id', '')),
            mode=config.get('mode', 'workspace-write'),
            timeout_s=float(config.get('timeout_s', 30.0)),
            allow_network=bool(config.get('allow_network', False)),
            allowed_commands=tuple(str(c) for c in config.get('allowed_commands', ())),
            client=config.get('client'),
        )
    raise TypeError(f'Unsupported DockerSandboxExecutionPlugin config: {type(config).__name__}')


def _effective_policy(config: DockerSandboxConfig, override: ExecutionPolicy | None) -> ExecutionPolicy:
    if override is None:
        return ExecutionPolicy(
            mode=config.mode,
            root=config.workspace_id or '.',
            timeout_s=config.timeout_s,
            allow_network=config.allow_network,
            allowed_commands=config.allowed_commands,
        )
    return ExecutionPolicy(
        mode=override.mode,
        root=override.root if override.root != '.' else (config.workspace_id or '.'),
        timeout_s=override.timeout_s,
        allow_network=override.allow_network,
        allowed_commands=override.allowed_commands or config.allowed_commands,
    )


def _normalize_sandbox_path(raw_path: str, *, allow_dot: bool = False) -> str:
    if not isinstance(raw_path, str) or '\x00' in raw_path or '\\' in raw_path:
        raise PermissionError(f'Invalid sandbox path: {raw_path!r}')
    stripped = raw_path.strip()
    if allow_dot and stripped in ('', '.', './'):
        return '.'
    if not stripped:
        raise PermissionError('Sandbox path cannot be empty')
    posix = PurePosixPath(stripped)
    if posix.is_absolute() or '..' in posix.parts:
        raise PermissionError(f'Sandbox path traversal blocked: {raw_path!r}')
    return posix.as_posix()


def _require_writable(policy: ExecutionPolicy, operation: str) -> None:
    if policy.mode == 'read-only':
        raise PermissionError(f'{operation} is blocked in read-only mode')


class _SandboxHttpTransport:
    """Shared authenticated httpx wrapper for Docker sandbox endpoints."""

    def __init__(self, config: DockerSandboxConfig) -> None:
        self.config = config
        self._owns_client = config.client is None
        headers = {SANDBOX_TOKEN_HEADER: config.token} if config.token else {}
        self.client = config.client or httpx.AsyncClient(
            base_url=config.base_url.rstrip('/'),
            headers=headers,
            timeout=httpx.Timeout(max(config.timeout_s + 5.0, 10.0)),
        )

    async def post(self, endpoint: str, payload: dict[str, Any], *, timeout_s: float | None = None) -> dict[str, Any]:
        headers = {SANDBOX_TOKEN_HEADER: self.config.token} if self.config.token else {}
        body = {'workspace_id': self.config.workspace_id, **payload}
        try:
            response = await self.client.post(
                endpoint,
                json=body,
                headers=headers,
                timeout=timeout_s or self.config.timeout_s,
            )
        except httpx.TimeoutException as exc:
            raise SandboxTransportError(f'Sandbox {endpoint} timed out: {exc}', uncertain=True) from exc
        except httpx.HTTPError as exc:
            raise SandboxTransportError(f'Sandbox {endpoint} transport error: {exc}', uncertain=True) from exc

        if response.status_code == 404:
            raise FileNotFoundError(response.text)
        if response.status_code in (401, 403):
            raise PermissionError(f'Sandbox authorization failed ({response.status_code})')
        if response.status_code >= 400:
            raise SandboxTransportError(
                f'Sandbox {endpoint} returned {response.status_code}: {response.text}',
                status_code=response.status_code,
            )
        data = response.json()
        if not isinstance(data, dict):
            raise SandboxTransportError(f'Invalid JSON response from sandbox {endpoint}')
        return data

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()


class DockerSandboxFilesystemService:
    """FilesystemService backed by the isolated Docker sandbox HTTP API."""

    def __init__(self, transport: _SandboxHttpTransport) -> None:
        self._transport = transport

    async def read(
        self,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> str:
        """Read UTF-8 text from ``path`` via ``/fs/read``."""
        if offset < 0:
            raise ValueError('offset must be >= 0')
        if limit is not None and limit < 1:
            raise ValueError('limit must be >= 1')
        norm = _normalize_sandbox_path(path)
        payload: dict[str, Any] = {'path': norm, 'raw_text': True}
        if offset > 0 or limit is not None:
            payload['raw_text'] = False
            payload['start_line'] = offset + 1
            payload['end_line'] = offset + (limit if limit is not None else 200)
        data = await self._transport.post('/fs/read', payload)
        return str(data.get('content', ''))

    async def write(
        self,
        path: str,
        content: str,
        *,
        policy: ExecutionPolicy | None = None,
    ) -> FileStat:
        """Write UTF-8 text to ``path`` via ``/fs/write``."""
        eff = _effective_policy(self._transport.config, policy)
        _require_writable(eff, 'Sandbox write')
        norm = _normalize_sandbox_path(path)
        data = await self._transport.post('/fs/write', {'path': norm, 'content': content, 'encoding': 'utf-8'})
        return FileStat(
            path=str(data.get('path', norm)),
            size_bytes=int(data.get('size', len(content.encode('utf-8')))),
            is_dir=False,
            is_symlink=False,
            modified_at=dt.datetime.now(dt.UTC),
        )

    async def edit(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        replace_all: bool = False,
        policy: ExecutionPolicy | None = None,
    ) -> FileStat:
        """Perform an exact text replacement via ``/fs/edit``."""
        stat, _ = await self.edit_with_diff(
            path,
            old_text,
            new_text,
            replace_all=replace_all,
            policy=policy,
        )
        return stat

    async def edit_with_diff(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        replace_all: bool = False,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[FileStat, str]:
        """Perform an exact text replacement via ``/fs/edit`` and return ``(FileStat, unified_diff)``."""
        eff = _effective_policy(self._transport.config, policy)
        _require_writable(eff, 'Sandbox edit')
        if not old_text:
            raise ValueError('old_text must be non-empty')
        norm = _normalize_sandbox_path(path)
        data = await self._transport.post(
            '/fs/edit',
            {'path': norm, 'target': old_text, 'replacement': new_text, 'replace_all': replace_all},
        )
        diff = str(data.get('diff', ''))
        if not diff:
            diff = ''.join(
                difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f'a/{norm}',
                    tofile=f'b/{norm}',
                )
            )
        stat = FileStat(
            path=str(data.get('path', norm)),
            size_bytes=int(data.get('size', 0)),
            is_dir=False,
            is_symlink=False,
            modified_at=dt.datetime.now(dt.UTC),
        )
        return stat, diff

    async def stat(self, path: str, *, policy: ExecutionPolicy | None = None) -> FileStat | None:
        """Return metadata for ``path`` via ``/fs/list`` or ``None`` if absent."""
        norm = _normalize_sandbox_path(path, allow_dot=True)
        try:
            data = await self._transport.post('/fs/list', {'path': norm, 'max_depth': 1, 'limit': 200})
        except FileNotFoundError:
            return None
        entries = data.get('entries', ())
        if norm == '.':
            return FileStat(path='.', size_bytes=0, is_dir=True)
        for item in entries:
            if item.get('path') == norm:
                return FileStat(
                    path=norm,
                    size_bytes=int(item.get('size', 0)),
                    is_dir=item.get('type') == 'dir',
                )
        return FileStat(path=norm, size_bytes=0, is_dir=True)

    async def list_dir(
        self,
        path: str = '.',
        *,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[DirEntry, ...]:
        """List direct children of ``path`` via ``/fs/list``."""
        norm = _normalize_sandbox_path(path, allow_dot=True)
        data = await self._transport.post('/fs/list', {'path': norm, 'max_depth': 1, 'limit': 500})
        entries: list[DirEntry] = []
        for item in data.get('entries', ()):
            entry_path = str(item.get('path', ''))
            entries.append(
                DirEntry(
                    name=PurePosixPath(entry_path).name or entry_path,
                    path=entry_path,
                    is_dir=item.get('type') == 'dir',
                    size_bytes=int(item.get('size', 0)),
                )
            )
        return tuple(entries)

    async def glob(
        self,
        pattern: str,
        *,
        path: str = '.',
        policy: ExecutionPolicy | None = None,
    ) -> tuple[str, ...]:
        """Return matching relative paths under ``path`` via ``/fs/list``."""
        if not pattern:
            raise ValueError('pattern must be non-empty')
        norm = _normalize_sandbox_path(path, allow_dot=True)
        data = await self._transport.post('/fs/list', {'path': norm, 'max_depth': 10, 'limit': 500})
        matches: list[str] = []
        for item in data.get('entries', ()):
            if item.get('type') == 'dir':
                continue
            entry_path = str(item.get('path', ''))
            name = PurePosixPath(entry_path).name
            if fnmatch.fnmatchcase(entry_path, pattern) or fnmatch.fnmatchcase(name, pattern):
                matches.append(entry_path)
        return tuple(sorted(matches))

    async def grep(
        self,
        pattern: str,
        *,
        path: str = '.',
        glob_filter: str | None = None,
        max_matches: int = 200,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[GrepMatch, ...]:
        """Search file contents via ``/fs/search``."""
        if not pattern:
            raise ValueError('pattern must be non-empty')
        if max_matches < 1:
            raise ValueError('max_matches must be >= 1')
        norm = _normalize_sandbox_path(path, allow_dot=True)
        payload: dict[str, Any] = {
            'pattern': pattern,
            'path': norm,
            'max_matches': min(max_matches, 200),
        }
        if glob_filter:
            payload['glob'] = glob_filter
        data = await self._transport.post('/fs/search', payload)
        return tuple(
            GrepMatch(
                path=str(item['path']),
                line_number=int(item['line']),
                line_text=str(item['text']),
            )
            for item in data.get('matches', ())
        )


@dataclass(slots=True)
class _RemoteBgTask:
    process_id: str
    command: str
    task: asyncio.Task[ShellResult]
    status: str = 'running'
    result: ShellResult | None = None

    def snapshot(self) -> BackgroundProcess:
        if self.status == 'running' and self.task.done():
            if self.task.cancelled():
                self.status = 'killed'
            else:
                self.result = self.task.result()
                self.status = 'exited'
        return BackgroundProcess(
            process_id=self.process_id,
            command=self.command,
            pid=None,
            status=self.status,  # type: ignore[arg-type]
            exit_code=self.result.exit_code if self.result else None,
            stdout_tail=self.result.stdout if self.result else '',
            stderr_tail=self.result.stderr if self.result else '',
        )


class DockerSandboxShellService:
    """ShellService delegating command execution to the Docker sandbox ``/run`` endpoint."""

    def __init__(self, transport: _SandboxHttpTransport) -> None:
        self._transport = transport
        self._bg: dict[str, _RemoteBgTask] = {}

    async def exec(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> ShellResult:
        """Execute a command to completion via ``/run``."""
        eff = _effective_policy(self._transport.config, policy)
        if eff.mode == 'read-only':
            raise PermissionError('Sandbox shell execution is blocked in read-only mode')
        cmd_text = command if isinstance(command, str) else ' '.join(command)
        if not cmd_text.strip():
            raise ValueError('command must be non-empty')
        timeout_s = max(1, int(round(eff.timeout_s)))
        start = time.monotonic()
        payload: dict[str, Any] = {
            'command': cmd_text,
            'language': 'bash',
            'code': cmd_text,
            'timeout_seconds': timeout_s,
        }
        if cwd is not None:
            payload['cwd'] = _normalize_sandbox_path(cwd, allow_dot=True)
        try:
            data = await self._transport.post('/run', payload, timeout_s=float(timeout_s) + 5.0)
        except SandboxTransportError as exc:
            if exc.status_code == 408:
                return ShellResult(
                    exit_code=-1,
                    stdout='',
                    stderr=str(exc),
                    timed_out=True,
                    duration_ms=int((time.monotonic() - start) * 1000),
                )
            raise
        duration_ms = int(data.get('duration_ms', int((time.monotonic() - start) * 1000)))
        return ShellResult(
            exit_code=int(data.get('exit_code', 0)),
            stdout=str(data.get('stdout', '')),
            stderr=str(data.get('stderr', '')),
            timed_out=bool(data.get('timed_out', False)),
            duration_ms=duration_ms,
        )

    async def spawn_background(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> BackgroundProcess:
        """Spawn an asynchronous sandbox ``/run`` task tracked by process_id."""
        eff = _effective_policy(self._transport.config, policy)
        if eff.mode == 'read-only':
            raise PermissionError('Sandbox shell execution is blocked in read-only mode')
        cmd_text = command if isinstance(command, str) else ' '.join(command)
        process_id = uuid.uuid4().hex[:12]
        task = asyncio.create_task(self.exec(command, cwd=cwd, policy=eff))
        tracked = _RemoteBgTask(process_id=process_id, command=cmd_text, task=task)
        self._bg[process_id] = tracked
        return tracked.snapshot()

    async def poll_background(self, process_id: str) -> BackgroundProcess:
        """Poll status of a tracked sandbox task."""
        tracked = self._bg.get(process_id)
        if tracked is None:
            raise KeyError(f'Unknown background process_id: {process_id!r}')
        await asyncio.sleep(0)
        return tracked.snapshot()

    async def kill_background(self, process_id: str) -> BackgroundProcess:
        """Cancel a tracked sandbox task."""
        tracked = self._bg.get(process_id)
        if tracked is None:
            raise KeyError(f'Unknown background process_id: {process_id!r}')
        if not tracked.task.done():
            tracked.task.cancel()
            await asyncio.gather(tracked.task, return_exceptions=True)
            tracked.status = 'killed'
        return tracked.snapshot()

    async def shutdown(self) -> None:
        """Cancel pending remote background tasks on disposal."""
        for process_id in list(self._bg):
            try:
                await self.kill_background(process_id)
            except Exception:
                pass


class DockerSandboxExecutionPlugin:
    """Plugin providing Docker-sandboxed FilesystemService and ShellService over httpx."""

    name: str = 'execution-docker-sandbox'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register FILESYSTEM_SERVICE and SHELL_SERVICE backed by sandbox HTTP API."""
        resolved = _resolve_config(config)
        transport = _SandboxHttpTransport(resolved)
        fs = DockerSandboxFilesystemService(transport)
        shell = DockerSandboxShellService(transport)
        ctx.provide(FILESYSTEM_SERVICE, fs)
        ctx.provide(SHELL_SERVICE, shell)
        ctx.scope.effect(shell.shutdown)
        ctx.scope.effect(transport.close)


assert isinstance(DockerSandboxFilesystemService(_SandboxHttpTransport(DockerSandboxConfig())), FilesystemService)
assert isinstance(DockerSandboxShellService(_SandboxHttpTransport(DockerSandboxConfig())), ShellService)
