"""Filesystem inspection, reading, writing, editing, and search routes for the sandbox server."""

from __future__ import annotations

import base64
import fnmatch
import os
import re
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, HTTPException

from .config import (
    IMAGE_MIME_TYPES,
    MAX_IMAGE_READ_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_SEARCH_FILE_BYTES,
    FsEditRequest,
    FsListRequest,
    FsReadRequest,
    FsSearchRequest,
    FsWriteRequest,
    _authorize,
)
from .workspace import (
    _assert_no_symlink_ancestors,
    _require_active_workspace,
    _workspace,
    _workspace_lock,
    _workspace_relative_path,
    _write_workspace_bytes,
)

fs_router = APIRouter()


@fs_router.post('/fs/list', dependencies=[Depends(_authorize)])
async def fs_list(request: FsListRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _require_active_workspace(root)
        relative = _workspace_relative_path(
            request.path, allowed_roots=('inputs', 'work', 'outputs'), allow_root_dot=True
        )
        entries: list[dict] = []
        truncated = False
        roots_to_walk: list[tuple[PurePosixPath, Path]]
        if relative == PurePosixPath('.'):
            roots_to_walk = [(PurePosixPath(name), root / name) for name in ('inputs', 'work', 'outputs')]
        else:
            target = _assert_no_symlink_ancestors(root, relative)
            if not target.exists():
                raise HTTPException(404, 'Path not found')
            if target.is_file():
                return {
                    'path': relative.as_posix(),
                    'entries': [{'path': relative.as_posix(), 'type': 'file', 'size': target.stat().st_size}],
                    'truncated': False,
                }
            roots_to_walk = [(relative, target)]

        def walk(rel_dir: PurePosixPath, fs_dir: Path, depth: int) -> None:
            nonlocal truncated
            if not fs_dir.is_dir() or fs_dir.is_symlink() or depth > request.max_depth:
                return
            for child in sorted(fs_dir.iterdir(), key=lambda item: item.name):
                if child.is_symlink():
                    continue
                child_rel = rel_dir / child.name
                if len(entries) >= request.limit:
                    truncated = True
                    return
                if child.is_dir():
                    entries.append({'path': child_rel.as_posix(), 'type': 'dir'})
                    if depth < request.max_depth:
                        walk(child_rel, child, depth + 1)
                elif child.is_file():
                    entries.append({'path': child_rel.as_posix(), 'type': 'file', 'size': child.stat().st_size})

        for rel_dir, fs_dir in roots_to_walk:
            if len(entries) >= request.limit:
                truncated = True
                break
            walk(rel_dir, fs_dir, 1)

        return {'path': relative.as_posix(), 'entries': entries, 'truncated': truncated}


@fs_router.post('/fs/read', dependencies=[Depends(_authorize)])
async def fs_read(request: FsReadRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _require_active_workspace(root)
        relative = _workspace_relative_path(request.path, allowed_roots=('inputs', 'work', 'outputs'))
        target = _assert_no_symlink_ancestors(root, relative)
        if not target.is_file():
            raise HTTPException(404, 'File not found')
        size = target.stat().st_size
        if size > MAX_OUTPUT_BYTES:
            raise HTTPException(413, 'File exceeds 20 MB limit')

        suffix = target.suffix.lower()
        if request.as_image:
            mime_type = IMAGE_MIME_TYPES.get(suffix)
            if not mime_type:
                raise HTTPException(400, 'Image read supports only PNG, JPEG, and WEBP files')
            if size > MAX_IMAGE_READ_BYTES:
                raise HTTPException(413, 'Image exceeds 4 MB limit')
            raw = target.read_bytes()
            return {
                'path': relative.as_posix(),
                'mime_type': mime_type,
                'size': len(raw),
                'content_b64': base64.b64encode(raw).decode(),
            }

        raw = target.read_bytes()
        if b'\x00' in raw[:4096]:
            raise HTTPException(400, 'Binary file cannot be read as text; inspect it with a script in the workspace')
        text = raw.decode('utf-8', errors='replace')
        if request.raw_text:
            truncated = len(text) > request.max_chars
            return {
                'path': relative.as_posix(),
                'size': len(raw),
                'content': text[: request.max_chars],
                'total_chars': len(text),
                'truncated': truncated,
            }
        lines = text.splitlines()
        total_lines = len(lines)
        start = max(1, request.start_line)
        end = min(total_lines, max(start, request.end_line))
        selected = lines[start - 1 : end]
        numbered = [f'{idx}: {line}' for idx, line in enumerate(selected, start=start)]
        joined = '\n'.join(numbered)
        truncated = end < total_lines
        if len(joined) > request.max_chars:
            joined = joined[: request.max_chars]
            truncated = True
        return {
            'path': relative.as_posix(),
            'start_line': start,
            'end_line': end,
            'total_lines': total_lines,
            'content': joined,
            'truncated': truncated,
        }


@fs_router.post('/fs/write', dependencies=[Depends(_authorize)])
async def fs_write(request: FsWriteRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _require_active_workspace(root)
        relative = _workspace_relative_path(request.path, allowed_roots=('work', 'outputs'))
        if len(relative.parts) < 2:
            raise HTTPException(400, 'File path must be inside work/ or outputs/')
        if request.encoding == 'base64':
            try:
                raw = base64.b64decode(request.content, validate=True)
            except Exception as exc:
                raise HTTPException(400, 'Invalid base64 content') from exc
        else:
            raw = request.content.encode('utf-8')
        digest, size = _write_workspace_bytes(root, relative, raw)
        return {'path': relative.as_posix(), 'size': size, 'sha256': digest}


@fs_router.post('/fs/edit', dependencies=[Depends(_authorize)])
async def fs_edit(request: FsEditRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _require_active_workspace(root)
        relative = _workspace_relative_path(request.path, allowed_roots=('work', 'outputs'))
        if len(relative.parts) < 2:
            raise HTTPException(400, 'File path must be inside work/ or outputs/')
        if not request.target:
            raise HTTPException(400, 'target must be non-empty')
        target = _assert_no_symlink_ancestors(root, relative)
        if not target.is_file():
            raise HTTPException(404, 'File not found')
        raw = target.read_bytes()
        if len(raw) > MAX_OUTPUT_BYTES:
            raise HTTPException(413, 'File exceeds 20 MB limit')
        if b'\x00' in raw[:4096]:
            raise HTTPException(400, 'Cannot text-edit a binary file')
        text = raw.decode('utf-8')
        occurrences = text.count(request.target)
        if occurrences == 0:
            raise HTTPException(400, 'Target text not found in file')
        if occurrences > 1 and not request.replace_all:
            raise HTTPException(
                400,
                f'Target text matched {occurrences} times; pass replace_all=True or include more surrounding lines',
            )
        updated = text.replace(request.target, request.replacement) if request.replace_all else text.replace(
            request.target, request.replacement, 1
        )
        replaced = occurrences if request.replace_all else 1
        digest, size = _write_workspace_bytes(root, relative, updated.encode('utf-8'))
        return {'path': relative.as_posix(), 'replacements': replaced, 'size': size, 'sha256': digest}


@fs_router.post('/fs/search', dependencies=[Depends(_authorize)])
async def fs_search(request: FsSearchRequest) -> dict:
    root = _workspace(request.workspace_id)
    async with _workspace_lock(root):
        _require_active_workspace(root)
        if not request.pattern:
            raise HTTPException(400, 'pattern must be non-empty')
        flags = re.IGNORECASE if request.case_insensitive else 0
        try:
            compiled = re.compile(request.pattern, flags)
        except re.error as exc:
            raise HTTPException(400, f'Invalid regex pattern: {exc}') from exc
        relative = _workspace_relative_path(
            request.path, allowed_roots=('inputs', 'work', 'outputs'), allow_root_dot=True
        )
        if relative == PurePosixPath('.'):
            roots = [(PurePosixPath(name), root / name) for name in ('inputs', 'work', 'outputs')]
        else:
            target = _assert_no_symlink_ancestors(root, relative)
            if not target.exists():
                raise HTTPException(404, 'Search path not found')
            roots = [(relative, target)]

        matches: list[dict] = []
        truncated = False
        files_scanned = 0

        def scan_file(rel_path: PurePosixPath, fs_path: Path) -> None:
            nonlocal truncated, files_scanned
            if fs_path.is_symlink() or not fs_path.is_file():
                return
            if request.glob and not fnmatch.fnmatchcase(rel_path.name, request.glob) and not fnmatch.fnmatchcase(
                rel_path.as_posix(), request.glob
            ):
                return
            if fs_path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                return
            files_scanned += 1
            raw = fs_path.read_bytes()
            if b'\x00' in raw[:4096]:
                return
            text = raw.decode('utf-8', errors='replace')
            for line_no, line in enumerate(text.splitlines(), start=1):
                if compiled.search(line):
                    if len(matches) >= request.max_matches:
                        truncated = True
                        return
                    matches.append({'path': rel_path.as_posix(), 'line': line_no, 'text': line[:400]})

        for rel_root, fs_root in roots:
            if truncated:
                break
            if fs_root.is_file():
                scan_file(rel_root, fs_root)
            elif fs_root.is_dir():
                for dirpath, dirnames, filenames in os.walk(fs_root):
                    dirnames[:] = sorted(
                        d for d in dirnames if not (Path(dirpath) / d).is_symlink()
                    )
                    for fname in sorted(filenames):
                        candidate = Path(dirpath) / fname
                        rel_candidate = rel_root / candidate.relative_to(fs_root).as_posix()
                        scan_file(PurePosixPath(rel_candidate.as_posix()), candidate)
                        if truncated:
                            break
                    if truncated:
                        break

        return {
            'pattern': request.pattern,
            'path': relative.as_posix(),
            'files_scanned': files_scanned,
            'matches': matches,
            'truncated': truncated,
        }
