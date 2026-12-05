"""Shared async SQLite WAL connection and BEGIN IMMEDIATE write serialization manager."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import aiosqlite

from harness.plugins.storage_sqlite.errors import StorageError
from harness.plugins.storage_sqlite.schema import SCHEMA_SQL

T = TypeVar('T')


class SqliteConnectionManager:
    """Owns the single aiosqlite.Connection, initialization lock, and serialized write lock."""

    def __init__(self, db_path: str | Path = '.harness/state.sqlite3', *, busy_timeout_ms: int = 5000) -> None:
        self._raw_path = str(db_path)
        self._busy_timeout_ms = busy_timeout_ms
        self._conn: aiosqlite.Connection | None = None
        self._init_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open the SQLite connection, enable WAL mode, and create normalized tables."""
        await self.ensure_conn()

    async def close(self) -> None:
        """Close the underlying SQLite connection if open."""
        async with self._init_lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                await conn.close()

    async def ensure_conn(self) -> aiosqlite.Connection:
        """Lazily open and initialize the shared SQLite WAL connection."""
        if self._conn is not None:
            return self._conn
        async with self._init_lock:
            if self._conn is not None:
                return self._conn
            if self._raw_path != ':memory:':
                Path(self._raw_path).parent.mkdir(parents=True, exist_ok=True)
            conn = await aiosqlite.connect(self._raw_path, isolation_level=None)
            conn.row_factory = aiosqlite.Row
            await conn.execute(f'PRAGMA busy_timeout={int(self._busy_timeout_ms)}')
            await conn.execute('PRAGMA foreign_keys=ON')
            await conn.execute('PRAGMA journal_mode=WAL')
            await conn.execute('PRAGMA synchronous=NORMAL')
            await conn.executescript(SCHEMA_SQL)
            self._conn = conn
            return conn

    async def run_write(self, fn: Callable[[aiosqlite.Connection], Awaitable[T]]) -> T:
        """Execute a transactional write callback inside a serialized BEGIN IMMEDIATE block."""
        conn = await self.ensure_conn()
        async with self._write_lock:
            for attempt in range(5):
                try:
                    await conn.execute('BEGIN IMMEDIATE')
                    try:
                        result = await fn(conn)
                    except BaseException:
                        await conn.execute('ROLLBACK')
                        raise
                    await conn.execute('COMMIT')
                    return result
                except aiosqlite.OperationalError as exc:
                    if 'locked' not in str(exc).lower() or attempt == 4:
                        raise
                    await asyncio.sleep(0.01 * (attempt + 1))
        raise StorageError('Unreachable write retry exit')  # pragma: no cover

    async def fetchone(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> aiosqlite.Row | None:
        """Execute a read query and return a single row or None."""
        cursor = await conn.execute(sql, params)
        try:
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def fetchall(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> list[aiosqlite.Row]:
        """Execute a read query and return all matching rows."""
        cursor = await conn.execute(sql, params)
        try:
            rows = await cursor.fetchall()
            return list(rows)
        finally:
            await cursor.close()
