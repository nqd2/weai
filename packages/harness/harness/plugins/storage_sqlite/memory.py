"""Owner-scoped long-term memory persistence repository for SqliteStorageStore."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import StorageAccessError
from harness.plugins.storage_sqlite.mappers import (
    dumps,
    format_dt,
    parse_dt,
    row_to_memory,
    utc_now,
)
from harness.seams.types import MemoryEntry


def memory_matches(entry: MemoryEntry, *, needle: str | None, required_tags: set[str]) -> bool:
    """Return True when entry satisfies optional tag and substring filters."""
    if required_tags and not required_tags.issubset(entry.tags):
        return False
    if needle is None:
        return True
    return needle in entry.key.lower() or needle in entry.content.lower()


class MemoryRepository:
    """Manages owner-scoped memory save, search, and delete operations."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""

        async def _tx(conn: aiosqlite.Connection) -> MemoryEntry:
            existing = await self._conn_mgr.fetchone(
                conn, 'SELECT owner_id, created_at FROM memories WHERE memory_id = ?', (entry.memory_id,)
            )
            now = utc_now()
            if existing is not None:
                if existing['owner_id'] != entry.owner_id:
                    raise StorageAccessError(f'Memory {entry.memory_id!r} is owned by another principal')
                created_at = parse_dt(existing['created_at'])
                await conn.execute(
                    """
                    UPDATE memories
                    SET namespace = ?, key = ?, content = ?, tags_json = ?, metadata_json = ?, updated_at = ?
                    WHERE memory_id = ? AND owner_id = ?
                    """,
                    (
                        entry.namespace,
                        entry.key,
                        entry.content,
                        dumps(list(entry.tags)),
                        dumps(dict(entry.metadata)),
                        format_dt(now),
                        entry.memory_id,
                        entry.owner_id,
                    ),
                )
            else:
                created_at = entry.created_at
                await conn.execute(
                    """
                    INSERT INTO memories (
                        memory_id, owner_id, namespace, key, content, tags_json, metadata_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.memory_id,
                        entry.owner_id,
                        entry.namespace,
                        entry.key,
                        entry.content,
                        dumps(list(entry.tags)),
                        dumps(dict(entry.metadata)),
                        format_dt(created_at),
                        format_dt(now),
                    ),
                )
            return MemoryEntry(
                memory_id=entry.memory_id,
                owner_id=entry.owner_id,
                namespace=entry.namespace,
                key=entry.key,
                content=entry.content,
                tags=tuple(entry.tags),
                metadata=dict(entry.metadata),
                created_at=created_at,
                updated_at=now,
            )

        return await self._conn_mgr.run_write(_tx)

    async def search_memory(
        self,
        owner_id: str,
        *,
        namespace: str | None = None,
        query: str | None = None,
        tags: Sequence[str] = (),
        limit: int = 20,
    ) -> tuple[MemoryEntry, ...]:
        """Search owner-scoped memory entries."""
        if limit < 1:
            return ()
        conn = await self._conn_mgr.ensure_conn()
        sql = 'SELECT * FROM memories WHERE owner_id = ?'
        params: list[Any] = [owner_id]
        if namespace is not None:
            sql += ' AND namespace = ?'
            params.append(namespace)
        sql += ' ORDER BY updated_at DESC'
        rows = await self._conn_mgr.fetchall(conn, sql, tuple(params))

        needle = query.lower() if query else None
        required_tags = set(tags)
        matches: list[MemoryEntry] = []
        for row in rows:
            entry = row_to_memory(row)
            if memory_matches(entry, needle=needle, required_tags=required_tags):
                matches.append(entry)
                if len(matches) >= limit:
                    break
        return tuple(matches)

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by owner_id."""

        async def _tx(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute(
                'DELETE FROM memories WHERE memory_id = ? AND owner_id = ?',
                (memory_id, owner_id),
            )
            deleted = cursor.rowcount > 0
            await cursor.close()
            return deleted

        return await self._conn_mgr.run_write(_tx)
