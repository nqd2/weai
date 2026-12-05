"""Owner-scoped memory storage operations backed by PostgreSQL/SQLAlchemy (`ar_ow_memory`)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Any

from harness.seams.types import MemoryEntry
from sqlalchemy import select

from weai.models.memories import Memory
from .errors import StorageAccessError
from .mappers import _json_safe, _utc


def _memory_row_to_entry(row: Memory) -> MemoryEntry:
    meta = row.meta if isinstance(row.meta, Mapping) else {}
    namespace = str(meta.get('harness_namespace') or 'default')
    if 'harness_key' in meta:
        key = str(meta['harness_key'])
    elif row.path:
        key = str(row.path)
    else:
        key = str(row.id)
    raw_tags = meta.get('harness_tags')
    tags = tuple(str(t) for t in raw_tags) if isinstance(raw_tags, (list, tuple)) else ()
    raw_metadata = meta.get('harness_metadata')
    metadata = dict(raw_metadata) if isinstance(raw_metadata, Mapping) else {}

    created_iso = meta.get('created_at_iso')
    updated_iso = meta.get('updated_at_iso')
    created_at = (
        _utc(dt.datetime.fromisoformat(created_iso))
        if isinstance(created_iso, str)
        else dt.datetime.fromtimestamp(int(row.created_at or 0), tz=dt.UTC)
    )
    updated_at = (
        _utc(dt.datetime.fromisoformat(updated_iso))
        if isinstance(updated_iso, str)
        else dt.datetime.fromtimestamp(int(row.updated_at or 0), tz=dt.UTC)
    )
    return MemoryEntry(
        memory_id=row.id,
        owner_id=row.user_id,
        namespace=namespace,
        key=key,
        content=row.content or '',
        tags=tags,
        metadata=metadata,
        created_at=created_at,
        updated_at=updated_at,
    )


class MemoryStorageMixin:
    """Owner-scoped persistent memory CRUD methods for WeAIPostgresStorageStore."""

    repository: Any

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry in PostgreSQL."""
        created_at = _utc(entry.created_at)
        updated_at = _utc(entry.updated_at)
        meta_payload = {
            'harness_namespace': entry.namespace,
            'harness_key': entry.key,
            'harness_tags': list(entry.tags),
            'harness_metadata': _json_safe(dict(entry.metadata)),
            'created_at_iso': created_at.isoformat(),
            'updated_at_iso': updated_at.isoformat(),
        }
        path_value = f'{entry.namespace}/{entry.key}' if entry.namespace else entry.key

        async with self.repository._session_factory() as db:
            async with db.begin():
                existing = await db.get(Memory, entry.memory_id)
                if existing is not None:
                    if existing.user_id != entry.owner_id:
                        raise StorageAccessError(f'Memory {entry.memory_id!r} is owned by another principal')
                    existing.path = path_value
                    existing.content = entry.content
                    existing.meta = meta_payload
                    existing.updated_at = int(updated_at.timestamp())
                    row = existing
                else:
                    row = Memory(
                        id=entry.memory_id,
                        user_id=entry.owner_id,
                        type='context',
                        path=path_value,
                        content=entry.content,
                        meta=meta_payload,
                        created_at=int(created_at.timestamp()),
                        updated_at=int(updated_at.timestamp()),
                    )
                    db.add(row)
            await db.refresh(row)
            return _memory_row_to_entry(row)

    async def search_memory(
        self,
        owner_id: str,
        *,
        namespace: str | None = None,
        query: str | None = None,
        tags: Sequence[str] = (),
        limit: int = 20,
    ) -> tuple[MemoryEntry, ...]:
        """Search owner-scoped memory entries persisted in PostgreSQL."""
        if limit < 1:
            return ()
        q = query.lower().strip() if query else ''
        req_tags = set(tags)
        matches: list[MemoryEntry] = []

        async with self.repository._session_factory() as db:
            rows = await db.scalars(
                select(Memory)
                .where(Memory.user_id == owner_id)
                .order_by(Memory.updated_at.desc(), Memory.created_at.desc())
            )
            for row in rows:
                entry = _memory_row_to_entry(row)
                if namespace is not None and entry.namespace != namespace:
                    continue
                if req_tags and not req_tags.issubset(set(entry.tags)):
                    continue
                if q and q not in entry.key.lower() and q not in entry.content.lower():
                    continue
                matches.append(entry)
                if len(matches) >= limit:
                    break
        return tuple(matches)

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by owner_id from PostgreSQL."""
        async with self.repository._session_factory() as db:
            async with db.begin():
                row = await db.get(Memory, memory_id)
                if row is None or row.user_id != owner_id:
                    return False
                await db.delete(row)
        return True
