"""Local SHA-256 content-addressed ArtifactService plugin."""

from __future__ import annotations

import asyncio
import codecs
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.seams.artifacts import ARTIFACT_SERVICE, ArtifactService, ArtifactTextSlice
from harness.seams.types import ArtifactRef

if TYPE_CHECKING:
    from harness.kernel.context import Context

_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_DEFAULT_MAX_READ_BYTES = 256 * 1024


class ArtifactError(RuntimeError):
    """Base error raised by LocalArtifactStore."""


class ArtifactNotFoundError(ArtifactError, FileNotFoundError):
    """Raised when an artifact_id does not exist or is malformed."""


class ArtifactAccessError(ArtifactError, PermissionError):
    """Raised when owner_id is missing or not authorized to access an artifact."""


class ArtifactIntegrityError(ArtifactError):
    """Raised when stored artifact bytes are missing or fail SHA-256 verification."""


@dataclass(frozen=True, slots=True)
class LocalArtifactConfig:
    """Configuration for LocalArtifactPlugin."""

    root_dir: str | Path = '.harness/artifacts'
    max_read_bytes: int = _DEFAULT_MAX_READ_BYTES


def _resolve_config(config: Any) -> LocalArtifactConfig:
    if config is None:
        return LocalArtifactConfig()
    if isinstance(config, LocalArtifactConfig):
        return config
    if isinstance(config, (str, Path)):
        return LocalArtifactConfig(root_dir=config)
    if isinstance(config, Mapping):
        raw_root = config.get('root_dir', config.get('path', '.harness/artifacts'))
        max_bytes = int(config.get('max_read_bytes', _DEFAULT_MAX_READ_BYTES))
        return LocalArtifactConfig(root_dir=raw_root, max_read_bytes=max_bytes)
    raise TypeError(f'Unsupported LocalArtifactPlugin config: {type(config).__name__}')


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _format_dt(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).isoformat()


def _parse_dt(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _is_valid_sha256(artifact_id: str) -> bool:
    return bool(_SHA256_RE.match(artifact_id))


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.tmp-', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _decode_utf8_window(raw: bytes, start: int, requested: int) -> tuple[str, int, int]:
    while raw and raw[0] & 0xC0 == 0x80:
        raw = raw[1:]
        start += 1
    decoder = codecs.getincrementaldecoder('utf-8')('strict')
    decoder.decode(raw, final=False)
    incomplete = decoder.getstate()[0]
    complete_bytes = len(raw) - len(incomplete)
    complete_text = raw[:complete_bytes].decode('utf-8', errors='strict')

    selected: list[str] = []
    consumed_bytes = 0
    for char in complete_text:
        char_bytes = len(char.encode('utf-8'))
        if selected and consumed_bytes + char_bytes > requested:
            break
        selected.append(char)
        consumed_bytes += char_bytes
        if consumed_bytes >= requested:
            break
    return ''.join(selected), start, consumed_bytes


class LocalArtifactStore:
    """Owner-checked immutable SHA-256 content-addressed artifact store."""

    def __init__(
        self,
        root_dir: str | Path = '.harness/artifacts',
        *,
        max_read_bytes: int = _DEFAULT_MAX_READ_BYTES,
    ) -> None:
        if max_read_bytes < 16:
            raise ValueError('max_read_bytes must be >= 16')
        self.root_dir = Path(root_dir)
        self.max_read_bytes = max_read_bytes
        self._lock = asyncio.Lock()

    def _blob_path(self, digest: str) -> Path:
        return self.root_dir / 'blobs' / digest[:2] / digest

    def _meta_path(self, digest: str) -> Path:
        return self.root_dir / 'meta' / f'{digest}.json'

    def _read_meta(self, digest: str) -> dict[str, Any] | None:
        meta_path = self._meta_path(digest)
        if not meta_path.is_file():
            return None
        return json.loads(meta_path.read_text(encoding='utf-8'))

    async def put_bytes(
        self,
        data: bytes,
        *,
        owner_id: str,
        content_type: str = 'application/octet-stream',
    ) -> ArtifactRef:
        """Persist raw bytes under an immutable SHA-256 digest."""
        if not owner_id:
            raise ValueError('owner_id is required')
        if not isinstance(data, bytes):
            raise TypeError('data must be bytes')

        digest = hashlib.sha256(data).hexdigest()
        size_bytes = len(data)
        async with self._lock:
            blob_path = self._blob_path(digest)
            if blob_path.exists():
                existing = blob_path.read_bytes()
                if hashlib.sha256(existing).hexdigest() != digest:
                    raise ArtifactIntegrityError(f'Corrupted existing CAS blob for {digest}')
            else:
                _atomic_write_bytes(blob_path, data)

            meta = self._read_meta(digest) or {
                'sha256': digest,
                'size_bytes': size_bytes,
                'owners': {},
            }
            owners: dict[str, Any] = meta.setdefault('owners', {})
            if owner_id in owners:
                owner_entry = owners[owner_id]
                created_at = _parse_dt(owner_entry['created_at'])
                recorded_type = owner_entry['content_type']
            else:
                created_at = _utc_now()
                recorded_type = content_type
                owners[owner_id] = {
                    'content_type': content_type,
                    'created_at': _format_dt(created_at),
                }
                meta_bytes = json.dumps(meta, ensure_ascii=False, sort_keys=True).encode('utf-8')
                _atomic_write_bytes(self._meta_path(digest), meta_bytes)

            return ArtifactRef(
                artifact_id=digest,
                sha256=digest,
                size_bytes=size_bytes,
                owner_id=owner_id,
                content_type=recorded_type,
                created_at=created_at,
            )

    async def put_text(
        self,
        text: str,
        *,
        owner_id: str,
        content_type: str = 'text/plain; charset=utf-8',
    ) -> ArtifactRef:
        """Persist UTF-8 text under an immutable SHA-256 digest."""
        if not isinstance(text, str):
            raise TypeError('text must be str')
        return await self.put_bytes(text.encode('utf-8'), owner_id=owner_id, content_type=content_type)

    async def get_ref(self, artifact_id: str, *, owner_id: str) -> ArtifactRef | None:
        """Return artifact metadata if owned by owner_id."""
        if not owner_id or not _is_valid_sha256(artifact_id):
            return None
        meta = self._read_meta(artifact_id)
        if meta is None:
            return None
        owner_entry = meta.get('owners', {}).get(owner_id)
        if owner_entry is None:
            return None
        return ArtifactRef(
            artifact_id=artifact_id,
            sha256=meta['sha256'],
            size_bytes=int(meta['size_bytes']),
            owner_id=owner_id,
            content_type=str(owner_entry['content_type']),
            created_at=_parse_dt(owner_entry['created_at']),
        )

    async def read_bytes(self, artifact_id: str, *, owner_id: str) -> bytes:
        """Return raw artifact bytes after verifying owner_id ownership and SHA-256 integrity."""
        meta = self._authorize(artifact_id, owner_id)
        blob_path = self._blob_path(artifact_id)
        if not blob_path.is_file():
            raise ArtifactIntegrityError(f'Missing CAS blob for artifact {artifact_id}')
        data = blob_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != meta['sha256']:
            raise ArtifactIntegrityError(f'Checksum mismatch for artifact {artifact_id}')
        return data

    async def read_text_range(
        self,
        artifact_id: str,
        offset: int = 0,
        limit: int = 24_000,
        owner_id: str = '',
    ) -> ArtifactTextSlice:
        """Read a bounded UTF-8-safe range from an owner-verified artifact."""
        data = await self.read_bytes(artifact_id, owner_id=owner_id)
        total_bytes = len(data)
        if offset < 0 or offset > total_bytes:
            raise ValueError(f'offset {offset} outside artifact bounds 0..{total_bytes}')
        if limit < 1:
            raise ValueError('limit must be >= 1')
        if offset == total_bytes:
            return ArtifactTextSlice(
                artifact_id=artifact_id,
                text='',
                offset=offset,
                next_offset=offset,
                total_bytes=total_bytes,
                has_more=False,
            )

        max_bytes = max(1, self.max_read_bytes - 3)
        requested = min(int(limit), max_bytes, total_bytes - offset)
        window_end = min(total_bytes, offset + min(max_bytes, requested + 3))
        text, start, consumed_bytes = _decode_utf8_window(data[offset:window_end], offset, requested)
        next_offset = start + consumed_bytes
        return ArtifactTextSlice(
            artifact_id=artifact_id,
            text=text,
            offset=start,
            next_offset=next_offset,
            total_bytes=total_bytes,
            has_more=next_offset < total_bytes,
        )

    def _authorize(self, artifact_id: str, owner_id: str) -> dict[str, Any]:
        if not _is_valid_sha256(artifact_id):
            raise ArtifactNotFoundError(f'Artifact {artifact_id!r} not found')
        meta = self._read_meta(artifact_id)
        if meta is None:
            raise ArtifactNotFoundError(f'Artifact {artifact_id!r} not found')
        if not owner_id or owner_id not in meta.get('owners', {}):
            raise ArtifactAccessError(f'Principal {owner_id!r} does not own artifact {artifact_id!r}')
        return meta


class LocalArtifactPlugin:
    """Plugin mounting LocalArtifactStore onto a Context under ARTIFACT_SERVICE."""

    name: str = 'artifacts-local'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount LocalArtifactStore and register ARTIFACT_SERVICE."""
        resolved = _resolve_config(config)
        store = LocalArtifactStore(resolved.root_dir, max_read_bytes=resolved.max_read_bytes)
        ctx.provide(ARTIFACT_SERVICE, store)


assert isinstance(LocalArtifactStore(), ArtifactService)
