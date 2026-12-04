"""Workspace filesystem isolation, metadata, input sync, and provenance helpers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import weakref
from collections import Counter
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from .config import MAX_INPUT_BYTES, MAX_OUTPUT_BYTES, SKILLS, _workspace_ttl_seconds

# The service has one event loop. Serialize the entire stage/run/collect operation.
_workspace_locks = weakref.WeakValueDictionary()


def _workspace_lock(root: Path):
    return _workspace_locks.setdefault(root, asyncio.Lock())


def _workspace(workspace_id: str) -> Path:
    if not re.fullmatch(r'[a-f0-9]{64}', workspace_id):
        raise HTTPException(400, 'Invalid workspace')
    return Path(os.getenv('AGENT_RUNTIME_SANDBOX_WORK_ROOT', '/tmp/agent-runtime-workspaces')) / workspace_id


def _workspace_uid(root: Path) -> int:
    # Stay inside the usual 65536-ID rootless Docker mapping. The broker owns
    # each workspace root, so its group is a durable reservation for this UID.
    low, count = 10000, 50000
    group = root.stat().st_gid
    if low <= group < low + count:
        return group
    occupied = {item.stat().st_gid for item in root.parent.iterdir() if item.is_dir()}
    start = int(root.name[:8], 16)
    for offset in range(count):
        candidate = low + (start + offset) % count
        if candidate not in occupied:
            return candidate
    raise HTTPException(503, 'Sandbox workspace capacity reached')


def _metadata_path(root: Path) -> Path:
    directory = root.parent / '.metadata'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    return directory / f'{root.name}.json'


def _cleanup_workspaces(base: Path) -> None:
    if not base.exists():
        return
    cutoff = time.time() - _workspace_ttl_seconds()
    for item in base.iterdir():
        if item.name == '.metadata' or not re.fullmatch(r'[a-f0-9]{64}', item.name):
            continue
        lock = _workspace_locks.get(item)
        if lock and lock.locked():
            continue
        if item.is_dir() and item.stat().st_mtime < cutoff:
            _remove_tree(item)
            _metadata_path(item).unlink(missing_ok=True)


def _remove_tree(path: Path) -> None:
    def retry_readonly(operation, target, error):
        if os.name != 'nt' or not isinstance(error, PermissionError):
            raise error
        os.chmod(target, stat.S_IWRITE)
        operation(target)

    shutil.rmtree(path, onexc=retry_readonly)


def _metadata(root: Path) -> dict:
    path = _metadata_path(root)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_metadata(root: Path, metadata: dict) -> None:
    path = _metadata_path(root)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as staged:
        json.dump(metadata, staged)
    Path(staged.name).replace(path)


def _relative_path(value: str, prefix: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (not value or '\\' in value or path.is_absolute() or '..' in path.parts
            or not path.parts or path.parts[0] != prefix):
        raise HTTPException(400, 'Invalid path')
    return path


def _reset_directory(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()
    elif path.exists():
        _remove_tree(path)
    path.mkdir()


def _seed_project(root: Path, inputs: dict[str, bytes], previous_revisions: dict, uid: int | None) -> None:
    """Start with editable project copies; later invocations preserve edits and deletions."""
    paths = [PurePosixPath(name) for name in inputs if name.startswith('inputs/project/')]
    names = Counter(path.name for path in paths)
    for path in paths:
        # Duplicate basenames remain addressable by upload ID under inputs/project/.
        if str(path) in previous_revisions or names[path.name] != 1:
            continue
        try:
            target = (root / 'work' / path.name).open('xb')
        except FileExistsError:
            continue
        with target:
            target.write(inputs[str(path)])
            if uid is not None:
                os.fchown(target.fileno(), uid, uid)
                os.fchmod(target.fileno(), 0o600)


def _regular_file(root: Path, relative: PurePosixPath) -> Path:
    target = root.joinpath(*relative.parts)
    if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        raise HTTPException(404, 'Output not found')
    if target.stat().st_size > MAX_OUTPUT_BYTES:
        raise HTTPException(413, 'Output exceeds 20 MB limit')
    return target


def _skill_script(skill: str | None, script: str | None) -> Path:
    if skill not in SKILLS or not script:
        raise HTTPException(400, 'Unknown skill or script')
    relative = _relative_path(script, 'scripts')
    root = Path(__file__).resolve().parent.parent / 'skills' / skill
    target = root.joinpath(*relative.parts)
    if target.suffix != '.py' or not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        raise HTTPException(400, 'Unknown skill or script')
    return target


def _validate_input_revisions(input_revisions: dict[str, int | str]) -> None:
    if len(input_revisions) > 30:
        raise HTTPException(413, 'Too many input files')
    for name, revision in input_revisions.items():
        relative = _relative_path(name, 'inputs')
        if not 2 <= len(relative.parts) <= 4:
            raise HTTPException(400, 'Invalid input path')
        if not (
            (type(revision) is int and revision >= 1)
            or (isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{64}', revision))
        ):
            raise HTTPException(400, 'Input revisions must match input files')


def _decode_inputs(inputs: dict[str, str], input_revisions: dict[str, int | str]) -> dict[str, bytes]:
    if len(inputs) > 30:
        raise HTTPException(413, 'Too many input files')
    decoded: dict[str, bytes] = {}
    total = 0
    for name, encoded in inputs.items():
        relative = _relative_path(name, 'inputs')
        if not 2 <= len(relative.parts) <= 4:
            raise HTTPException(400, 'Invalid input path')
        try:
            content = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise HTTPException(400, 'Invalid input content') from exc
        total += len(content)
        if total > MAX_INPUT_BYTES:
            raise HTTPException(413, 'Inputs exceed 40 MB limit')
        decoded[str(relative)] = content
    if not set(decoded).issubset(set(input_revisions)):
        raise HTTPException(400, 'Input revisions must match input files')
    if any(
        isinstance(input_revisions[path], str) and hashlib.sha256(content).hexdigest() != input_revisions[path]
        for path, content in decoded.items()
    ):
        raise HTTPException(400, 'Workspace input checksum mismatch')
    return decoded


def _ensure_workspace_dirs(root: Path) -> int | None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    input_dir = root / 'inputs'
    if input_dir.is_symlink() or (input_dir.exists() and not input_dir.is_dir()):
        input_dir.unlink()
    input_dir.mkdir(exist_ok=True)
    for name in ('outputs', 'work'):
        directory = root / name
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            directory.unlink()
        directory.mkdir(mode=0o700, exist_ok=True)
    os.utime(root, None)
    uid = None
    if os.name == 'posix' and os.geteuid() == 0:
        uid = _workspace_uid(root)
        os.chown(root, 0, uid)
        root.chmod(0o1770)
        os.chown(input_dir, 0, uid)
        input_dir.chmod(0o550)
        for directory in (root / 'outputs', root / 'work'):
            os.chown(directory, uid, uid)
            directory.chmod(0o700)
    return uid


def _existing_input_ok(root: Path, path: str) -> bool:
    target = root.joinpath(*PurePosixPath(path).parts)
    if target.is_symlink() or not target.is_file():
        return False
    return target.resolve().is_relative_to(root.resolve())


def _sync_workspace_inputs(
    root: Path,
    input_revisions: dict[str, int | str],
    inputs: dict[str, str],
    *,
    allow_missing: bool,
) -> tuple[bool, list[str], int | None]:
    ttl = _workspace_ttl_seconds()
    if root.is_dir() and root.stat().st_mtime < time.time() - ttl:
        _remove_tree(root)
        _metadata_path(root).unlink(missing_ok=True)
    _cleanup_workspaces(root.parent)
    _validate_input_revisions(input_revisions)
    decoded = _decode_inputs(inputs, input_revisions)
    metadata = _metadata(root)
    previous_revisions = metadata.get('input_revisions', {})
    if root.exists() and (
        not metadata
        or any(
            path not in input_revisions
            or (path.startswith('inputs/project/') and input_revisions[path] != revision)
            for path, revision in previous_revisions.items()
        )
    ):
        # Scratch files may be derived from any previous input. Drop them when scope narrows.
        _remove_tree(root)
        metadata = {}
        previous_revisions = {}

    missing = [
        path
        for path, revision in sorted(input_revisions.items())
        if path not in decoded
        and (previous_revisions.get(path) != revision or not _existing_input_ok(root, path))
    ]
    if missing:
        if allow_missing:
            return False, missing, None
        raise HTTPException(400, 'Input revisions must match input files')

    # Verify total size of retained + newly uploaded inputs does not exceed MAX_INPUT_BYTES.
    total_bytes = sum(len(content) for content in decoded.values())
    for path in input_revisions:
        if path not in decoded:
            target = root.joinpath(*PurePosixPath(path).parts)
            total_bytes += target.stat().st_size
    if total_bytes > MAX_INPUT_BYTES:
        raise HTTPException(413, 'Inputs exceed 40 MB limit')

    uid = _ensure_workspace_dirs(root)
    input_dir = root / 'inputs'
    if decoded or 'input_revisions' not in metadata or previous_revisions != input_revisions:
        for name, content in decoded.items():
            target = root.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
                raise HTTPException(400, 'Invalid input path')
            if os.name == 'nt' and target.exists():
                target.chmod(0o600)
            target.write_bytes(content)
            target.chmod(0o400)
            if uid is not None:
                os.chown(target, 0, uid)
                target.chmod(0o440)
                for directory in target.relative_to(input_dir).parents:
                    current = input_dir / directory
                    current.chmod(0o550)
                    os.chown(current, 0, uid)
        _seed_project(root, decoded, previous_revisions, uid)
        metadata['input_revisions'] = input_revisions
        _save_metadata(root, metadata)
    return True, [], uid


def _require_active_workspace(root: Path) -> None:
    _cleanup_workspaces(root.parent)
    if not root.exists() or root.stat().st_mtime < time.time() - _workspace_ttl_seconds():
        raise HTTPException(404, 'Workspace expired')
    os.utime(root, None)


def _assert_no_symlink_ancestors(root: Path, relative: PurePosixPath) -> Path:
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise HTTPException(400, 'Symlinks are not allowed')
    resolved_root = root.resolve()
    if current.exists() and not current.resolve().is_relative_to(resolved_root):
        raise HTTPException(400, 'Invalid path')
    if not current.parent.resolve().is_relative_to(resolved_root):
        raise HTTPException(400, 'Invalid path')
    return current


def _workspace_relative_path(
    value: str,
    *,
    allowed_roots: tuple[str, ...],
    allow_root_dot: bool = False,
) -> PurePosixPath:
    if not isinstance(value, str) or '\x00' in value or '\\' in value:
        raise HTTPException(400, 'Invalid path')
    stripped = value.strip()
    if allow_root_dot and stripped in {'', '.', './'}:
        return PurePosixPath('.')
    path = PurePosixPath(stripped)
    if not path.parts or path.is_absolute() or '..' in path.parts or path.parts[0] not in allowed_roots:
        raise HTTPException(400, f'Path must be under {"/ or ".join(allowed_roots)}/')
    return path


def _record_output_provenance(root: Path, relative: PurePosixPath, raw: bytes) -> None:
    if relative.parts[0] != 'outputs':
        return
    metadata = _metadata(root)
    input_revisions = metadata.get('input_revisions', {})
    outputs = metadata.setdefault('outputs', {})
    outputs[relative.as_posix()] = {
        'sha256': hashlib.sha256(raw).hexdigest(),
        'input_paths': sorted(input_revisions),
        'input_revisions': input_revisions,
    }
    _save_metadata(root, metadata)


def _write_workspace_bytes(root: Path, relative: PurePosixPath, raw: bytes) -> tuple[str, int]:
    if len(raw) > MAX_OUTPUT_BYTES:
        raise HTTPException(413, 'File exceeds 20 MB limit')
    uid = _workspace_uid(root) if (os.name == 'posix' and os.geteuid() == 0) else None
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise HTTPException(400, 'Invalid parent directory')
        if not current.exists():
            current.mkdir(mode=0o700)
            if uid is not None:
                os.chown(current, uid, uid)
    target = _assert_no_symlink_ancestors(root, relative)
    if target.exists() and target.is_dir():
        raise HTTPException(400, 'Cannot overwrite a directory')
    with tempfile.NamedTemporaryFile(mode='wb', dir=target.parent, delete=False) as staged_file:
        staged_file.write(raw)
        staged = Path(staged_file.name)
    staged.chmod(0o600)
    if uid is not None:
        os.chown(staged, uid, uid)
    if os.name == 'nt' and target.exists():
        target.chmod(0o600)
    staged.replace(target)
    digest = hashlib.sha256(raw).hexdigest()
    _record_output_provenance(root, relative, raw)
    return digest, len(raw)


def _read_output(root: Path, path: str) -> dict:
    _cleanup_workspaces(root.parent)
    rel = _relative_path(path, 'outputs')
    if not root.exists() or root.stat().st_mtime < time.time() - _workspace_ttl_seconds():
        raise HTTPException(404, 'Workspace expired')
    target = _regular_file(root, rel)
    os.utime(root, None)
    provenance = _metadata(root).get('outputs', {}).get(rel.as_posix())
    content = target.read_bytes()
    if not provenance or provenance.get('sha256') != hashlib.sha256(content).hexdigest():
        raise HTTPException(409, 'Output provenance is unavailable or has changed')
    return {'content_b64': base64.b64encode(content).decode(), 'size': len(content),
            'input_paths': provenance['input_paths'], 'input_revisions': provenance['input_revisions']}
