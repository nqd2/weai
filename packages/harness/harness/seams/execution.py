"""Filesystem and shell execution capability seams with explicit execution policy."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey

ExecutionMode = Literal['read-only', 'workspace-write', 'full']


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    """Sandboxing and filesystem boundary applied to execution services."""

    mode: ExecutionMode = 'read-only'
    root: str = '.'
    timeout_s: float = 30.0
    allow_network: bool = False
    allowed_commands: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FileStat:
    """Metadata for a workspace path."""

    path: str
    size_bytes: int
    is_dir: bool
    is_symlink: bool = False
    modified_at: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class DirEntry:
    """Single directory listing entry."""

    name: str
    path: str
    is_dir: bool
    size_bytes: int = 0


@dataclass(frozen=True, slots=True)
class GrepMatch:
    """Single text search match inside a workspace file."""

    path: str
    line_number: int
    line_text: str


@dataclass(frozen=True, slots=True)
class ShellResult:
    """Outcome of a bounded foreground shell execution."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class BackgroundProcess:
    """Status snapshot of a background shell process."""

    process_id: str
    command: str
    pid: int | None
    status: Literal['running', 'exited', 'killed']
    exit_code: int | None = None
    stdout_tail: str = ''
    stderr_tail: str = ''


@runtime_checkable
class FilesystemService(Protocol):
    """Policy-constrained workspace filesystem operations."""

    async def read(
        self,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> str:
        """Read UTF-8 text from ``path`` within ``policy`` boundaries."""
        ...

    async def write(
        self,
        path: str,
        content: str,
        *,
        policy: ExecutionPolicy | None = None,
    ) -> FileStat:
        """Write text to ``path``, failing closed in ``read-only`` mode."""
        ...

    async def edit(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        replace_all: bool = False,
        policy: ExecutionPolicy | None = None,
    ) -> FileStat:
        """Perform an exact text replacement on ``path``, failing closed in ``read-only`` mode."""
        ...

    async def stat(self, path: str, *, policy: ExecutionPolicy | None = None) -> FileStat | None:
        """Return metadata for ``path`` or ``None`` if absent."""
        ...

    async def glob(
        self,
        pattern: str,
        *,
        path: str = '.',
        policy: ExecutionPolicy | None = None,
    ) -> tuple[str, ...]:
        """Return matching relative paths under ``path``."""
        ...

    async def grep(
        self,
        pattern: str,
        *,
        path: str = '.',
        glob_filter: str | None = None,
        max_matches: int = 200,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[GrepMatch, ...]:
        """Search file contents for ``pattern`` within ``policy`` boundaries."""
        ...

    async def list_dir(
        self,
        path: str = '.',
        *,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[DirEntry, ...]:
        """List direct children of ``path``."""
        ...


@runtime_checkable
class ShellService(Protocol):
    """Policy-constrained foreground and background command execution."""

    async def exec(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> ShellResult:
        """Execute a command to completion within timeout and sandbox policy."""
        ...

    async def spawn_background(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> BackgroundProcess:
        """Spawn a tracked background process within sandbox policy."""
        ...

    async def poll_background(self, process_id: str) -> BackgroundProcess:
        """Poll status and recent output of a tracked background process."""
        ...

    async def kill_background(self, process_id: str) -> BackgroundProcess:
        """Terminate a tracked background process."""
        ...


FILESYSTEM_SERVICE: ServiceKey[FilesystemService] = ServiceKey('filesystem')
SHELL_SERVICE: ServiceKey[ShellService] = ServiceKey('shell')
