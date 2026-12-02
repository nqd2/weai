"""Local host FilesystemService and ShellService with strict root confinement and process-tree control."""

from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import fnmatch
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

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

DEFAULT_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    '.env',
    '.env.*',
    '*.pem',
    '*.key',
    '*.p12',
    '*.pfx',
    'id_rsa',
    'id_rsa.*',
    'id_ed25519',
    'id_ed25519.*',
    '.ssh/*',
    '.aws/*',
    '.npmrc',
    '.pypirc',
)

_MAX_READ_FILE_BYTES = 5 * 1024 * 1024
_MAX_GREP_FILE_BYTES = 2 * 1024 * 1024
_MAX_SHELL_OUTPUT_BYTES = 1024 * 1024
_BG_TAIL_MAX_CHARS = 16_000
_SHELL_META_RE = re.compile(r'[;&|`$><\n\r]')


class ExecutionPolicyError(PermissionError):
    """Raised when an operation violates ExecutionPolicy or forbidden path rules."""


class PathEscapeError(PermissionError):
    """Raised when a path escapes the configured workspace root via traversal or symlink."""


@dataclass(frozen=True, slots=True)
class LocalHostConfig:
    """Configuration for LocalHostExecutionPlugin."""

    mode: ExecutionMode = 'read-only'
    root: str = '.'
    timeout_s: float = 30.0
    allow_network: bool = False
    allowed_commands: tuple[str, ...] = ()
    forbidden_patterns: tuple[str, ...] = DEFAULT_FORBIDDEN_PATTERNS
    respect_gitignore: bool = True
    lock_root: bool = False
    windows_shell: str = 'powershell'
    max_file_bytes: int = _MAX_READ_FILE_BYTES
    max_output_bytes: int = _MAX_SHELL_OUTPUT_BYTES


def _resolve_config(config: Any) -> LocalHostConfig:
    if config is None:
        return LocalHostConfig()
    if isinstance(config, LocalHostConfig):
        return config
    if isinstance(config, ExecutionPolicy):
        return LocalHostConfig(
            mode=config.mode,
            root=config.root,
            timeout_s=config.timeout_s,
            allow_network=config.allow_network,
            allowed_commands=config.allowed_commands,
        )
    if isinstance(config, (str, Path)):
        return LocalHostConfig(root=str(config))
    if isinstance(config, Mapping):
        return _config_from_mapping(config)
    raise TypeError(f'Unsupported LocalHostExecutionPlugin config: {type(config).__name__}')


def _config_from_mapping(config: Mapping[str, Any]) -> LocalHostConfig:
    raw_forbidden = config.get('forbidden_patterns')
    forbidden = tuple(str(p) for p in raw_forbidden) if raw_forbidden is not None else DEFAULT_FORBIDDEN_PATTERNS
    raw_allowed = config.get('allowed_commands', ())
    return LocalHostConfig(
        mode=config.get('mode', 'read-only'),
        root=str(config.get('root', '.')),
        timeout_s=float(config.get('timeout_s', 30.0)),
        allow_network=bool(config.get('allow_network', False)),
        allowed_commands=tuple(str(c) for c in raw_allowed),
        forbidden_patterns=forbidden,
        respect_gitignore=bool(config.get('respect_gitignore', True)),
        lock_root=bool(config.get('lock_root', False)),
        windows_shell=str(config.get('windows_shell', 'powershell')),
        max_file_bytes=int(config.get('max_file_bytes', _MAX_READ_FILE_BYTES)),
        max_output_bytes=int(config.get('max_output_bytes', _MAX_SHELL_OUTPUT_BYTES)),
    )


def _effective_policy(base: LocalHostConfig, override: ExecutionPolicy | None) -> ExecutionPolicy:
    if override is None:
        return ExecutionPolicy(
            mode=base.mode,
            root=base.root,
            timeout_s=base.timeout_s,
            allow_network=base.allow_network,
            allowed_commands=base.allowed_commands,
        )
    root = override.root if override.root != '.' else base.root
    if base.lock_root:
        base_real = Path(os.path.realpath(base.root))
        override_real = Path(os.path.realpath(root))
        if not override_real.is_relative_to(base_real):
            raise PathEscapeError(f'Policy root {root!r} escapes locked workspace root')
    return ExecutionPolicy(
        mode=override.mode,
        root=root,
        timeout_s=override.timeout_s,
        allow_network=override.allow_network,
        allowed_commands=override.allowed_commands or base.allowed_commands,
    )


def _matches_forbidden(rel_posix: str, name: str, patterns: tuple[str, ...]) -> bool:
    if rel_posix == '.':
        return False
    lowered_rel = rel_posix.lower()
    lowered_name = name.lower()
    for pat in patterns:
        norm_pat = pat.replace('\\', '/').lstrip('/').lower()
        if fnmatch.fnmatchcase(lowered_name, norm_pat) or fnmatch.fnmatchcase(lowered_rel, norm_pat):
            return True
    return False


def _validate_logical_candidate(root_real: Path, raw_path: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip() or '\x00' in raw_path:
        raise PathEscapeError(f'Invalid path: {raw_path!r}')
    candidate_in = Path(raw_path)
    if candidate_in.is_absolute():
        norm = Path(os.path.normpath(str(candidate_in)))
    else:
        if candidate_in.drive:
            raise PathEscapeError(f'Drive-relative path not allowed: {raw_path!r}')
        norm = Path(os.path.normpath(os.path.join(str(root_real), raw_path)))
    if not norm.is_relative_to(root_real):
        raise PathEscapeError(f'Path {raw_path!r} traverses outside workspace root')
    return norm


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, 'is_junction', None)
    return bool(is_junction()) if callable(is_junction) else False


def _check_ancestors_no_escape(root_real: Path, logical_target: Path) -> None:
    rel = logical_target.relative_to(root_real)
    cur = root_real
    for part in rel.parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            link_real = Path(os.path.realpath(cur))
            if not link_real.is_relative_to(root_real):
                raise PathEscapeError(f'Symlink {cur} escapes workspace root')


def _resolve_confined_path(
    root: str | Path,
    raw_path: str,
    *,
    forbidden_patterns: tuple[str, ...],
    check_forbidden: bool = True,
) -> tuple[Path, Path, str]:
    root_real = Path(os.path.realpath(root))
    logical = _validate_logical_candidate(root_real, raw_path)
    _check_ancestors_no_escape(root_real, logical)

    real_target = Path(os.path.realpath(logical))
    if not real_target.is_relative_to(root_real):
        raise PathEscapeError(f'Resolved path {raw_path!r} escapes workspace root')

    logical_rel = logical.relative_to(root_real).as_posix() if logical != root_real else '.'
    real_rel = real_target.relative_to(root_real).as_posix() if real_target != root_real else '.'

    if check_forbidden and (
        _matches_forbidden(logical_rel, logical.name, forbidden_patterns)
        or _matches_forbidden(real_rel, real_target.name, forbidden_patterns)
    ):
        raise ExecutionPolicyError(f'Access to forbidden path {real_rel!r} is denied')

    return root_real, real_target, real_rel


def _stat_for(target: Path, rel_posix: str, is_symlink: bool = False) -> FileStat:
    st = target.stat()
    mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.UTC)
    return FileStat(
        path=rel_posix,
        size_bytes=0 if target.is_dir() else st.st_size,
        is_dir=target.is_dir(),
        is_symlink=is_symlink or target.is_symlink(),
        modified_at=mtime,
    )


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode('utf-8')
    fd, tmp_name = tempfile.mkstemp(prefix='.harness-tmp-', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _read_utf8_text(target: Path, max_bytes: int) -> str:
    size = target.stat().st_size
    if size > max_bytes:
        raise ValueError(f'File {target.name!r} exceeds max_file_bytes ({size} > {max_bytes})')
    raw = target.read_bytes()
    if b'\x00' in raw[:4096]:
        raise ValueError(f'Binary file {target.name!r} cannot be read as UTF-8 text')
    return raw.decode('utf-8')


@dataclass(frozen=True, slots=True)
class _IgnoreRule:
    negated: bool
    anchored: bool
    dir_only: bool
    pattern: str


class _GitIgnoreMatcher:
    """Lightweight .gitignore rule evaluator."""

    def __init__(self, rules: tuple[_IgnoreRule, ...]) -> None:
        self._rules = rules

    @classmethod
    def from_root(cls, root_real: Path, enabled: bool) -> _GitIgnoreMatcher:
        if not enabled:
            return cls(())
        gitignore = root_real / '.gitignore'
        if not gitignore.is_file() or gitignore.is_symlink():
            return cls(())
        rules: list[_IgnoreRule] = []
        for raw_line in gitignore.read_text(encoding='utf-8', errors='replace').splitlines():
            rule = _parse_gitignore_line(raw_line)
            if rule is not None:
                rules.append(rule)
        return cls(tuple(rules))

    def is_ignored(self, rel_posix: str, *, is_dir: bool) -> bool:
        parts = PurePosixPath(rel_posix).parts
        if '.git' in parts:
            return True
        ignored = False
        name = parts[-1] if parts else rel_posix
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            matched = _match_gitignore_rule(rule, rel_posix, name)
            if matched:
                ignored = not rule.negated
        return ignored


def _parse_gitignore_line(raw_line: str) -> _IgnoreRule | None:
    line = raw_line.strip()
    if not line or line.startswith('#'):
        return None
    negated = line.startswith('!')
    if negated:
        line = line[1:].strip()
    if not line:
        return None
    dir_only = line.endswith('/')
    if dir_only:
        line = line.rstrip('/')
    anchored = line.startswith('/')
    if anchored:
        line = line.lstrip('/')
    return _IgnoreRule(negated=negated, anchored=anchored, dir_only=dir_only, pattern=line)


def _match_gitignore_rule(rule: _IgnoreRule, rel_posix: str, name: str) -> bool:
    pat = rule.pattern
    if rule.anchored or '/' in pat:
        return fnmatch.fnmatchcase(rel_posix, pat) or rel_posix.startswith(f'{pat}/')
    return fnmatch.fnmatchcase(name, pat)


def _build_unified_diff(rel_posix: str, before: str, after: str) -> str:
    diff_lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f'a/{rel_posix}',
        tofile=f'b/{rel_posix}',
    )
    return ''.join(diff_lines)


def _require_writable(policy: ExecutionPolicy, operation: str) -> None:
    if policy.mode == 'read-only':
        raise ExecutionPolicyError(f'{operation} is blocked in read-only mode')


class LocalFilesystemService:
    """Strict workspace-confined FilesystemService implementation."""

    def __init__(self, config: LocalHostConfig) -> None:
        self._config = config

    def _resolve(self, path: str, policy: ExecutionPolicy | None) -> tuple[ExecutionPolicy, Path, Path, str]:
        eff = _effective_policy(self._config, policy)
        root_real, target, rel = _resolve_confined_path(
            eff.root,
            path,
            forbidden_patterns=self._config.forbidden_patterns,
        )
        return eff, root_real, target, rel

    async def read(
        self,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
        policy: ExecutionPolicy | None = None,
    ) -> str:
        """Read UTF-8 text from ``path`` within ``policy`` boundaries."""
        if offset < 0:
            raise ValueError('offset must be >= 0')
        if limit is not None and limit < 1:
            raise ValueError('limit must be >= 1')
        _, _, target, rel = self._resolve(path, policy)
        if not target.is_file():
            raise FileNotFoundError(f'File not found: {rel}')
        text = await asyncio.to_thread(_read_utf8_text, target, self._config.max_file_bytes)
        if offset == 0 and limit is None:
            return text
        lines = text.splitlines(keepends=True)
        end = offset + limit if limit is not None else None
        return ''.join(lines[offset:end])

    async def write(
        self,
        path: str,
        content: str,
        *,
        policy: ExecutionPolicy | None = None,
    ) -> FileStat:
        """Write text to ``path``, failing closed in ``read-only`` mode."""
        eff, root_real, target, rel = self._resolve(path, policy)
        _require_writable(eff, 'Filesystem write')
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f'Cannot overwrite directory: {rel}')
        await asyncio.to_thread(_atomic_write_text, target, content)
        if not Path(os.path.realpath(target)).is_relative_to(root_real):
            raise PathEscapeError(f'Written target {rel!r} escaped root')
        return _stat_for(target, rel)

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
        """Perform an exact text replacement and return ``(FileStat, unified_diff)``."""
        eff, _, target, rel = self._resolve(path, policy)
        _require_writable(eff, 'Filesystem edit')
        if not old_text:
            raise ValueError('old_text must be non-empty')
        if not target.is_file():
            raise FileNotFoundError(f'File not found: {rel}')

        def _do_edit() -> tuple[FileStat, str]:
            before = _read_utf8_text(target, self._config.max_file_bytes)
            count = before.count(old_text)
            if count == 0:
                raise ValueError(f'Target text not found in {rel}')
            if count > 1 and not replace_all:
                raise ValueError(f'Target text matched {count} times in {rel}; pass replace_all=True')
            after = before.replace(old_text, new_text) if replace_all else before.replace(old_text, new_text, 1)
            _atomic_write_text(target, after)
            return _stat_for(target, rel), _build_unified_diff(rel, before, after)

        return await asyncio.to_thread(_do_edit)

    async def stat(self, path: str, *, policy: ExecutionPolicy | None = None) -> FileStat | None:
        """Return metadata for ``path`` or ``None`` if absent."""
        eff = _effective_policy(self._config, policy)
        root_real = Path(os.path.realpath(eff.root))
        logical = _validate_logical_candidate(root_real, path)
        _check_ancestors_no_escape(root_real, logical)
        real_target = Path(os.path.realpath(logical))
        if not real_target.is_relative_to(root_real):
            raise PathEscapeError(f'Path {path!r} escapes workspace root')
        rel = real_target.relative_to(root_real).as_posix() if real_target != root_real else '.'
        if _matches_forbidden(rel, real_target.name, self._config.forbidden_patterns):
            raise ExecutionPolicyError(f'Access to forbidden path {rel!r} is denied')
        if not real_target.exists():
            return None
        return _stat_for(real_target, rel, is_symlink=logical.is_symlink())

    async def list_dir(
        self,
        path: str = '.',
        *,
        policy: ExecutionPolicy | None = None,
    ) -> tuple[DirEntry, ...]:
        """List direct children of ``path``."""
        _, root_real, target, rel = self._resolve(path, policy)
        if not target.exists():
            raise FileNotFoundError(f'Directory not found: {rel}')
        if not target.is_dir():
            raise NotADirectoryError(f'Not a directory: {rel}')

        def _scan() -> tuple[DirEntry, ...]:
            entries: list[DirEntry] = []
            for child in sorted(target.iterdir(), key=lambda item: item.name):
                if _is_link_or_junction(child) and not Path(os.path.realpath(child)).is_relative_to(root_real):
                    continue
                child_rel = child.relative_to(root_real).as_posix()
                if _matches_forbidden(child_rel, child.name, self._config.forbidden_patterns):
                    continue
                is_dir = child.is_dir()
                size = 0 if is_dir else child.stat().st_size
                entries.append(DirEntry(name=child.name, path=child_rel, is_dir=is_dir, size_bytes=size))
            return tuple(entries)

        return await asyncio.to_thread(_scan)

    async def glob(
        self,
        pattern: str,
        *,
        path: str = '.',
        policy: ExecutionPolicy | None = None,
    ) -> tuple[str, ...]:
        """Return matching relative paths under ``path``."""
        if not pattern:
            raise ValueError('pattern must be non-empty')
        _, root_real, target, rel = self._resolve(path, policy)
        if not target.exists():
            raise FileNotFoundError(f'Directory not found: {rel}')

        def _walk() -> tuple[str, ...]:
            matcher = _GitIgnoreMatcher.from_root(root_real, self._config.respect_gitignore)
            results: list[str] = []
            for file_path, file_rel in self._iter_safe_files(root_real, target, matcher):
                rel_from_base = file_path.relative_to(target).as_posix() if target.is_dir() else file_path.name
                if fnmatch.fnmatchcase(rel_from_base, pattern) or fnmatch.fnmatchcase(file_rel, pattern):
                    results.append(file_rel)
            return tuple(sorted(results))

        return await asyncio.to_thread(_walk)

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
        if not pattern:
            raise ValueError('pattern must be non-empty')
        if max_matches < 1:
            raise ValueError('max_matches must be >= 1')
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f'Invalid regex pattern: {exc}') from exc

        _, root_real, target, rel = self._resolve(path, policy)
        if not target.exists():
            raise FileNotFoundError(f'Path not found: {rel}')

        def _search() -> tuple[GrepMatch, ...]:
            matcher = _GitIgnoreMatcher.from_root(root_real, self._config.respect_gitignore)
            matches: list[GrepMatch] = []
            for file_path, file_rel in self._iter_safe_files(root_real, target, matcher):
                if glob_filter and not _matches_glob_filter(file_rel, file_path.name, glob_filter):
                    continue
                if _grep_single_file(file_path, file_rel, compiled, matches, max_matches):
                    break
            return tuple(matches)

        return await asyncio.to_thread(_search)

    def _iter_safe_files(
        self,
        root_real: Path,
        base: Path,
        matcher: _GitIgnoreMatcher,
    ) -> list[tuple[Path, str]]:
        if base.is_file():
            rel = base.relative_to(root_real).as_posix()
            if _matches_forbidden(rel, base.name, self._config.forbidden_patterns):
                return []
            return [(base, rel)]
        collected: list[tuple[Path, str]] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            cur_dir = Path(dirpath)
            dirnames[:] = self._filter_dirnames(root_real, cur_dir, dirnames, matcher)
            for fname in sorted(filenames):
                candidate = cur_dir / fname
                if not self._is_safe_file(root_real, candidate, matcher):
                    continue
                collected.append((candidate, candidate.relative_to(root_real).as_posix()))
        return collected

    def _filter_dirnames(
        self,
        root_real: Path,
        cur_dir: Path,
        dirnames: list[str],
        matcher: _GitIgnoreMatcher,
    ) -> list[str]:
        kept: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur_dir / dname
            if _is_link_or_junction(dpath) and not Path(os.path.realpath(dpath)).is_relative_to(root_real):
                continue
            rel = dpath.relative_to(root_real).as_posix()
            if matcher.is_ignored(rel, is_dir=True):
                continue
            if _matches_forbidden(rel, dname, self._config.forbidden_patterns):
                continue
            kept.append(dname)
        return kept

    def _is_safe_file(self, root_real: Path, candidate: Path, matcher: _GitIgnoreMatcher) -> bool:
        if _is_link_or_junction(candidate) and not Path(os.path.realpath(candidate)).is_relative_to(root_real):
            return False
        real_file = Path(os.path.realpath(candidate))
        if not real_file.is_relative_to(root_real) or not real_file.is_file():
            return False
        rel = candidate.relative_to(root_real).as_posix()
        if matcher.is_ignored(rel, is_dir=False):
            return False
        return not _matches_forbidden(rel, candidate.name, self._config.forbidden_patterns)


def _matches_glob_filter(file_rel: str, name: str, glob_filter: str) -> bool:
    return fnmatch.fnmatchcase(name, glob_filter) or fnmatch.fnmatchcase(file_rel, glob_filter)


def _grep_single_file(
    file_path: Path,
    file_rel: str,
    compiled: re.Pattern[str],
    matches: list[GrepMatch],
    max_matches: int,
) -> bool:
    if file_path.stat().st_size > _MAX_GREP_FILE_BYTES:
        return False
    raw = file_path.read_bytes()
    if b'\x00' in raw[:4096]:
        return False
    text = raw.decode('utf-8', errors='replace')
    for line_no, line in enumerate(text.splitlines(), start=1):
        if compiled.search(line):
            matches.append(GrepMatch(path=file_rel, line_number=line_no, line_text=line[:500]))
            if len(matches) >= max_matches:
                return True
    return False


def _extract_command_head(command: str | Sequence[str]) -> str:
    if isinstance(command, str):
        if _SHELL_META_RE.search(command):
            raise ExecutionPolicyError('Shell metacharacters are not allowed with allowlisted commands')
        parts = shlex.split(command, posix=(sys.platform != 'win32'))
        return Path(parts[0]).name.lower() if parts else ''
    if not command:
        raise ValueError('command must be non-empty')
    return Path(command[0]).name.lower()


def _enforce_shell_policy(command: str | Sequence[str], policy: ExecutionPolicy) -> None:
    if policy.mode == 'read-only':
        if not policy.allowed_commands:
            raise ExecutionPolicyError('Shell execution is disabled in read-only mode')
        head = _extract_command_head(command)
        allowed = {item.lower() for item in policy.allowed_commands}
        if head not in allowed:
            raise ExecutionPolicyError(f'Command {head!r} is not in read-only allowed_commands')
        return
    if policy.allowed_commands:
        head = _extract_command_head(command)
        allowed = {item.lower() for item in policy.allowed_commands}
        if head not in allowed:
            raise ExecutionPolicyError(f'Command {head!r} is not in allowed_commands')


def _resolve_shell_cwd(policy: ExecutionPolicy, cwd: str | None) -> Path:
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
    _, resolved, rel = _resolve_confined_path(root_real, cwd, forbidden_patterns=(), check_forbidden=False)
    if not resolved.is_dir():
        raise NotADirectoryError(f'Working directory does not exist: {rel}')
    return resolved


def _windows_shell_argv(command: str, windows_shell: str) -> list[str]:
    if windows_shell == 'cmd':
        comspec = os.environ.get('COMSPEC', 'cmd.exe')
        return [comspec, '/d', '/s', '/c', command]
    exe = shutil.which('powershell.exe') or shutil.which('pwsh')
    if exe is None:
        comspec = os.environ.get('COMSPEC', 'cmd.exe')
        return [comspec, '/d', '/s', '/c', command]
    return [exe, '-NoProfile', '-NonInteractive', '-Command', command]


async def _spawn_subprocess(
    command: str | Sequence[str],
    cwd: Path,
    windows_shell: str,
) -> asyncio.subprocess.Process:
    kwargs: dict[str, Any] = {
        'cwd': str(cwd),
        'stdout': asyncio.subprocess.PIPE,
        'stderr': asyncio.subprocess.PIPE,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        argv = _windows_shell_argv(command, windows_shell) if isinstance(command, str) else list(command)
        return await asyncio.create_subprocess_exec(*argv, **kwargs)
    kwargs['start_new_session'] = True
    if isinstance(command, str):
        return await asyncio.create_subprocess_shell(command, **kwargs)
    return await asyncio.create_subprocess_exec(*command, **kwargs)


def _kill_process_tree_sync(proc: asyncio.subprocess.Process) -> None:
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


async def _kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    _kill_process_tree_sync(proc)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except (TimeoutError, ProcessLookupError):
        pass


async def _read_bounded_stream(stream: asyncio.StreamReader | None, max_bytes: int) -> str:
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


async def _pump_tail(stream: asyncio.StreamReader | None, buf: deque[str]) -> None:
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
        eff = _effective_policy(self._config, policy)
        _enforce_shell_policy(command, eff)
        work_dir = _resolve_shell_cwd(eff, cwd)

        start = time.monotonic()
        proc = await _spawn_subprocess(command, work_dir, self._config.windows_shell)
        stdout_task = asyncio.create_task(_read_bounded_stream(proc.stdout, self._config.max_output_bytes))
        stderr_task = asyncio.create_task(_read_bounded_stream(proc.stderr, self._config.max_output_bytes))
        timed_out = False
        try:
            async with asyncio.timeout(eff.timeout_s):
                exit_code = await proc.wait()
        except TimeoutError:
            timed_out = True
            await _kill_and_reap(proc)
            exit_code = proc.returncode if proc.returncode is not None else -1
        except asyncio.CancelledError:
            await _kill_and_reap(proc)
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
        eff = _effective_policy(self._config, policy)
        _enforce_shell_policy(command, eff)
        work_dir = _resolve_shell_cwd(eff, cwd)
        proc = await _spawn_subprocess(command, work_dir, self._config.windows_shell)
        process_id = uuid.uuid4().hex[:12]
        cmd_str = command if isinstance(command, str) else ' '.join(command)
        tracked = _TrackedProcess(process_id=process_id, command=cmd_str, proc=proc)
        tracked.tasks = [
            asyncio.create_task(_pump_tail(proc.stdout, tracked.stdout_lines)),
            asyncio.create_task(_pump_tail(proc.stderr, tracked.stderr_lines)),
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
            await _kill_and_reap(tracked.proc)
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


class LocalHostExecutionPlugin:
    """Plugin providing confined local FilesystemService and ShellService."""

    name: str = 'execution-local'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register FILESYSTEM_SERVICE and SHELL_SERVICE onto ``ctx``."""
        resolved = _resolve_config(config)
        if ctx.workspace and resolved.root == '.':
            resolved = LocalHostConfig(
                mode=resolved.mode,
                root=str(ctx.workspace),
                timeout_s=resolved.timeout_s,
                allow_network=resolved.allow_network,
                allowed_commands=resolved.allowed_commands,
                forbidden_patterns=resolved.forbidden_patterns,
                respect_gitignore=resolved.respect_gitignore,
                lock_root=resolved.lock_root,
                windows_shell=resolved.windows_shell,
                max_file_bytes=resolved.max_file_bytes,
                max_output_bytes=resolved.max_output_bytes,
            )
        fs = LocalFilesystemService(resolved)
        shell = LocalShellService(resolved)
        ctx.provide(FILESYSTEM_SERVICE, fs)
        ctx.provide(SHELL_SERVICE, shell)
        ctx.scope.effect(shell.shutdown)


assert isinstance(LocalFilesystemService(LocalHostConfig()), FilesystemService)
assert isinstance(LocalShellService(LocalHostConfig()), ShellService)
