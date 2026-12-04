"""Strict workspace-confined LocalFilesystemService implementation."""

from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import fnmatch
import os
import re
import tempfile
from pathlib import Path

from harness.plugins.execution.gitignore import GitIgnoreMatcher
from harness.plugins.execution.policy import (
    MAX_GREP_FILE_BYTES,
    ExecutionPolicyError,
    LocalHostConfig,
    PathEscapeError,
    check_ancestors_no_escape,
    effective_policy,
    is_link_or_junction,
    matches_forbidden,
    resolve_confined_path,
    validate_logical_candidate,
)
from harness.seams.execution import DirEntry, ExecutionPolicy, FileStat, FilesystemService, GrepMatch


def stat_for(target: Path, rel_posix: str, is_symlink: bool = False) -> FileStat:
    """Build a FileStat snapshot for an existing target path."""
    st = target.stat()
    mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.UTC)
    return FileStat(
        path=rel_posix,
        size_bytes=0 if target.is_dir() else st.st_size,
        is_dir=target.is_dir(),
        is_symlink=is_symlink or target.is_symlink(),
        modified_at=mtime,
    )


def atomic_write_text(target: Path, text: str) -> None:
    """Write UTF-8 text atomically via mkstemp + fsync + os.replace."""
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


def read_utf8_text(target: Path, max_bytes: int) -> str:
    """Read UTF-8 text while enforcing max_bytes and binary null-byte guards."""
    size = target.stat().st_size
    if size > max_bytes:
        raise ValueError(f'File {target.name!r} exceeds max_file_bytes ({size} > {max_bytes})')
    raw = target.read_bytes()
    if b'\x00' in raw[:4096]:
        raise ValueError(f'Binary file {target.name!r} cannot be read as UTF-8 text')
    return raw.decode('utf-8')


def build_unified_diff(rel_posix: str, before: str, after: str) -> str:
    """Render a unified diff between before and after file contents."""
    diff_lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f'a/{rel_posix}',
        tofile=f'b/{rel_posix}',
    )
    return ''.join(diff_lines)


def require_writable(policy: ExecutionPolicy, operation: str) -> None:
    """Reject mutating filesystem operations under read-only ExecutionPolicy."""
    if policy.mode == 'read-only':
        raise ExecutionPolicyError(f'{operation} is blocked in read-only mode')


def matches_glob_filter(file_rel: str, name: str, glob_filter: str) -> bool:
    """Match a file basename or relative POSIX path against glob_filter."""
    return fnmatch.fnmatchcase(name, glob_filter) or fnmatch.fnmatchcase(file_rel, glob_filter)


def grep_single_file(
    file_path: Path,
    file_rel: str,
    compiled: re.Pattern[str],
    matches: list[GrepMatch],
    max_matches: int,
) -> bool:
    """Search one non-binary text file and append up to max_matches hits."""
    if file_path.stat().st_size > MAX_GREP_FILE_BYTES:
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


class LocalFilesystemService:
    """Strict workspace-confined FilesystemService implementation."""

    def __init__(self, config: LocalHostConfig) -> None:
        self._config = config

    def _resolve(self, path: str, policy: ExecutionPolicy | None) -> tuple[ExecutionPolicy, Path, Path, str]:
        eff = effective_policy(self._config, policy)
        root_real, target, rel = resolve_confined_path(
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
        text = await asyncio.to_thread(read_utf8_text, target, self._config.max_file_bytes)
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
        require_writable(eff, 'Filesystem write')
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f'Cannot overwrite directory: {rel}')
        await asyncio.to_thread(atomic_write_text, target, content)
        if not Path(os.path.realpath(target)).is_relative_to(root_real):
            raise PathEscapeError(f'Written target {rel!r} escaped root')
        return stat_for(target, rel)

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
        require_writable(eff, 'Filesystem edit')
        if not old_text:
            raise ValueError('old_text must be non-empty')
        if not target.is_file():
            raise FileNotFoundError(f'File not found: {rel}')

        def _do_edit() -> tuple[FileStat, str]:
            before = read_utf8_text(target, self._config.max_file_bytes)
            count = before.count(old_text)
            if count == 0:
                raise ValueError(f'Target text not found in {rel}')
            if count > 1 and not replace_all:
                raise ValueError(f'Target text matched {count} times in {rel}; pass replace_all=True')
            after = before.replace(old_text, new_text) if replace_all else before.replace(old_text, new_text, 1)
            atomic_write_text(target, after)
            return stat_for(target, rel), build_unified_diff(rel, before, after)

        return await asyncio.to_thread(_do_edit)

    async def stat(self, path: str, *, policy: ExecutionPolicy | None = None) -> FileStat | None:
        """Return metadata for ``path`` or ``None`` if absent."""
        eff = effective_policy(self._config, policy)
        root_real = Path(os.path.realpath(eff.root))
        logical = validate_logical_candidate(root_real, path)
        check_ancestors_no_escape(root_real, logical)
        real_target = Path(os.path.realpath(logical))
        if not real_target.is_relative_to(root_real):
            raise PathEscapeError(f'Path {path!r} escapes workspace root')
        rel = real_target.relative_to(root_real).as_posix() if real_target != root_real else '.'
        if matches_forbidden(rel, real_target.name, self._config.forbidden_patterns):
            raise ExecutionPolicyError(f'Access to forbidden path {rel!r} is denied')
        if not real_target.exists():
            return None
        return stat_for(real_target, rel, is_symlink=logical.is_symlink())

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
                if is_link_or_junction(child) and not Path(os.path.realpath(child)).is_relative_to(root_real):
                    continue
                child_rel = child.relative_to(root_real).as_posix()
                if matches_forbidden(child_rel, child.name, self._config.forbidden_patterns):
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
            matcher = GitIgnoreMatcher.from_root(root_real, self._config.respect_gitignore)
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
            matcher = GitIgnoreMatcher.from_root(root_real, self._config.respect_gitignore)
            matches: list[GrepMatch] = []
            for file_path, file_rel in self._iter_safe_files(root_real, target, matcher):
                if glob_filter and not matches_glob_filter(file_rel, file_path.name, glob_filter):
                    continue
                if grep_single_file(file_path, file_rel, compiled, matches, max_matches):
                    break
            return tuple(matches)

        return await asyncio.to_thread(_search)

    def _iter_safe_files(
        self,
        root_real: Path,
        base: Path,
        matcher: GitIgnoreMatcher,
    ) -> list[tuple[Path, str]]:
        if base.is_file():
            rel = base.relative_to(root_real).as_posix()
            if matches_forbidden(rel, base.name, self._config.forbidden_patterns):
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
        matcher: GitIgnoreMatcher,
    ) -> list[str]:
        kept: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur_dir / dname
            if is_link_or_junction(dpath) and not Path(os.path.realpath(dpath)).is_relative_to(root_real):
                continue
            rel = dpath.relative_to(root_real).as_posix()
            if matcher.is_ignored(rel, is_dir=True):
                continue
            if matches_forbidden(rel, dname, self._config.forbidden_patterns):
                continue
            kept.append(dname)
        return kept

    def _is_safe_file(self, root_real: Path, candidate: Path, matcher: GitIgnoreMatcher) -> bool:
        if is_link_or_junction(candidate) and not Path(os.path.realpath(candidate)).is_relative_to(root_real):
            return False
        real_file = Path(os.path.realpath(candidate))
        if not real_file.is_relative_to(root_real) or not real_file.is_file():
            return False
        rel = candidate.relative_to(root_real).as_posix()
        if matcher.is_ignored(rel, is_dir=False):
            return False
        return not matches_forbidden(rel, candidate.name, self._config.forbidden_patterns)


assert isinstance(LocalFilesystemService(LocalHostConfig()), FilesystemService)
