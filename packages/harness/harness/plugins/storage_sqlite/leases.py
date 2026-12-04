"""Run execution lease acquisition and fenced heartbeat repository."""

from __future__ import annotations

import datetime as dt

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import LeaseConflictError, RunNotFoundError, StaleFenceError
from harness.plugins.storage_sqlite.mappers import format_dt, row_to_lease, utc_now
from harness.seams.types import LeaseRecord


class LeasesRepository:
    """Manages fenced run execution leases and heartbeats."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def acquire_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Acquire or take over an expired run execution lease with a new fencing token."""
        if not owner_token:
            raise ValueError('owner_token is required')
        if ttl_seconds < 0:
            raise ValueError('ttl_seconds must be >= 0')

        async def _tx(conn: aiosqlite.Connection) -> LeaseRecord:
            run_row = await self._conn_mgr.fetchone(conn, 'SELECT 1 FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            now = utc_now()
            expires_at = now + dt.timedelta(seconds=ttl_seconds)
            existing_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
            if existing_row is None:
                fence = 1
                await conn.execute(
                    """
                    INSERT INTO leases (run_id, owner_token, fencing_token, expires_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (run_id, owner_token, fence, format_dt(expires_at), format_dt(now)),
                )
                return LeaseRecord(
                    run_id=run_id,
                    owner_token=owner_token,
                    fencing_token=fence,
                    expires_at=expires_at,
                )

            existing = row_to_lease(existing_row)
            if existing.expires_at > now and existing.owner_token != owner_token:
                raise LeaseConflictError(
                    f'Run {run_id!r} lease is active under another owner until {existing.expires_at.isoformat()}'
                )

            fence = existing.fencing_token + 1
            await conn.execute(
                """
                UPDATE leases
                SET owner_token = ?, fencing_token = ?, expires_at = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (owner_token, fence, format_dt(expires_at), format_dt(now), run_id),
            )
            return LeaseRecord(
                run_id=run_id,
                owner_token=owner_token,
                fencing_token=fence,
                expires_at=expires_at,
            )

        return await self._conn_mgr.run_write(_tx)

    async def heartbeat_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        fencing_token: int,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Renew an active lease only if owner_token and fencing_token match."""
        if ttl_seconds < 0:
            raise ValueError('ttl_seconds must be >= 0')

        async def _tx(conn: aiosqlite.Connection) -> LeaseRecord:
            row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
            if row is None:
                raise StaleFenceError(f'No active lease for run {run_id!r}')
            existing = row_to_lease(row)
            now = utc_now()
            if existing.owner_token != owner_token or existing.fencing_token != fencing_token:
                raise StaleFenceError(f'Stale lease heartbeat for run {run_id!r}')
            if existing.expires_at <= now:
                raise StaleFenceError(f'Lease for run {run_id!r} has already expired')

            expires_at = now + dt.timedelta(seconds=ttl_seconds)
            await conn.execute(
                'UPDATE leases SET expires_at = ?, updated_at = ? WHERE run_id = ? AND fencing_token = ?',
                (format_dt(expires_at), format_dt(now), run_id, fencing_token),
            )
            return LeaseRecord(
                run_id=run_id,
                owner_token=owner_token,
                fencing_token=fencing_token,
                expires_at=expires_at,
            )

        return await self._conn_mgr.run_write(_tx)
