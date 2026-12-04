"""Sessions and runs repository operations for SqliteStorageStore."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    SessionNotFoundError,
    StaleFenceError,
    StorageAccessError,
)
from harness.plugins.storage_sqlite.mappers import (
    dumps,
    format_dt,
    row_to_lease,
    row_to_run_status,
    row_to_session,
    utc_now,
)
from harness.seams.types import (
    ConversationEngineBinding,
    RunBinding,
    RunState,
    RunStatus,
    SessionRecord,
)


def validate_idempotent_run(
    row: aiosqlite.Row,
    *,
    session_id: str,
    owner_id: str,
    binding: RunBinding,
    request_hash: str,
) -> RunStatus:
    """Verify owner, session, binding, and request_hash for idempotent run reuse."""
    existing = row_to_run_status(row)
    if existing.owner_id != owner_id or existing.session_id != session_id:
        raise IdempotencyConflictError('idempotency_key already bound to a different owner or session')
    if existing.binding != binding:
        raise BindingMismatchError('idempotency_key already bound to a different RunBinding')
    if row['request_hash'] != request_hash:
        raise IdempotencyConflictError('idempotency_key reused with a different request_hash')
    return existing


class SessionsRunsRepository:
    """Manages sessions and runs persistence, idempotency, fencing, and quarantine guards."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def create_or_get_session(
        self,
        session_id: str,
        *,
        owner_id: str,
        binding: ConversationEngineBinding,
        metadata: Mapping[str, Any] | None = None,
    ) -> SessionRecord:
        """Create a session or return the existing one, rejecting owner or binding mismatches."""

        async def _tx(conn: aiosqlite.Connection) -> SessionRecord:
            row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM sessions WHERE session_id = ?', (session_id,))
            if row is not None:
                existing = row_to_session(row)
                if existing.owner_id != owner_id:
                    raise StorageAccessError(f'Session {session_id!r} is owned by another principal')
                if existing.binding != binding:
                    raise BindingMismatchError(
                        f'Session {session_id!r} bound to {existing.binding}, got {binding}'
                    )
                return existing

            now = utc_now()
            meta = dict(metadata or {})
            await conn.execute(
                """
                INSERT INTO sessions (session_id, owner_id, engine_type, engine_version, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, owner_id, binding.engine_type, binding.engine_version, dumps(meta), format_dt(now)),
            )
            return SessionRecord(
                session_id=session_id,
                owner_id=owner_id,
                binding=binding,
                created_at=now,
                metadata=meta,
            )

        return await self._conn_mgr.run_write(_tx)

    async def list_sessions(
        self,
        owner_id: str,
        *,
        limit: int = 100,
    ) -> tuple[SessionRecord, ...]:
        """List persisted sessions owned by ``owner_id`` ordered newest first."""
        if limit < 1:
            raise ValueError('limit must be >= 1')
        conn = await self._conn_mgr.ensure_conn()
        rows = await self._conn_mgr.fetchall(
            conn,
            'SELECT * FROM sessions WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?',
            (owner_id, limit),
        )
        return tuple(row_to_session(row) for row in rows)

    async def create_or_get_run(
        self,
        run_id: str,
        *,
        session_id: str,
        owner_id: str,
        binding: RunBinding,
        idempotency_key: str,
        request_hash: str,
    ) -> RunStatus:
        """Idempotently create or return a run keyed by idempotency_key."""

        async def _tx(conn: aiosqlite.Connection) -> RunStatus:
            existing_idem = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM runs WHERE idempotency_key = ?', (idempotency_key,)
            )
            if existing_idem is not None:
                return validate_idempotent_run(
                    existing_idem,
                    session_id=session_id,
                    owner_id=owner_id,
                    binding=binding,
                    request_hash=request_hash,
                )

            existing_id = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if existing_id is not None:
                raise IdempotencyConflictError(f'Run {run_id!r} already exists with a different idempotency_key')

            session_row = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM sessions WHERE session_id = ?', (session_id,)
            )
            if session_row is None:
                raise SessionNotFoundError(f'Session {session_id!r} not found')
            session = row_to_session(session_row)
            if session.owner_id != owner_id:
                raise StorageAccessError(f'Session {session_id!r} is owned by another principal')
            if not binding.matches_conversation(session.binding):
                raise BindingMismatchError(
                    f'RunBinding {binding.engine_type}:{binding.engine_version} mismatches '
                    f'session binding {session.binding.engine_type}:{session.binding.engine_version}'
                )

            now = utc_now()
            await conn.execute(
                """
                INSERT INTO runs (
                    run_id, session_id, owner_id, status, engine_type, engine_version,
                    engine_run_id, engine_thread_id, tool_contract_version, skill_snapshot_version,
                    latest_sequence, checkpoint_version, idempotency_key, request_hash,
                    cancel_requested, error, updated_at
                ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 0, NULL, ?)
                """,
                (
                    run_id,
                    session_id,
                    owner_id,
                    binding.engine_type,
                    binding.engine_version,
                    binding.engine_run_id,
                    binding.engine_thread_id,
                    binding.tool_contract_version,
                    binding.skill_snapshot_version,
                    idempotency_key,
                    request_hash,
                    format_dt(now),
                ),
            )
            return RunStatus(
                run_id=run_id,
                session_id=session_id,
                owner_id=owner_id,
                status='queued',
                binding=binding,
                latest_sequence=0,
                checkpoint_version=0,
                idempotency_key=idempotency_key,
                cancel_requested=False,
                error=None,
                updated_at=now,
            )

        return await self._conn_mgr.run_write(_tx)

    async def get_run_status(self, run_id: str, *, owner_id: str | None = None) -> RunStatus | None:
        """Return owner-scoped run status, binding, checkpoint version, and latest sequence."""
        conn = await self._conn_mgr.ensure_conn()
        row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if row is None:
            return None
        if owner_id is not None and row['owner_id'] != owner_id:
            return None
        return row_to_run_status(row)

    async def update_run_status(
        self,
        run_id: str,
        *,
        status: RunState,
        cancel_requested: bool | None = None,
        error: str | None = None,
        fencing_token: int | None = None,
    ) -> RunStatus:
        """Update run status, enforcing fencing token checks and quarantine blocks."""

        async def _tx(conn: aiosqlite.Connection) -> RunStatus:
            run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            now = utc_now()
            if fencing_token is not None:
                await self._verify_fencing(conn, run_id, fencing_token, now)

            await self._verify_quarantine_transition(conn, run_id, status)

            next_cancel = int(cancel_requested) if cancel_requested is not None else int(run_row['cancel_requested'])
            next_error = error if error is not None else run_row['error']
            await conn.execute(
                """
                UPDATE runs
                SET status = ?, cancel_requested = ?, error = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (status, next_cancel, next_error, format_dt(now), run_id),
            )
            updated = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            assert updated is not None
            return row_to_run_status(updated)

        return await self._conn_mgr.run_write(_tx)

    async def _verify_fencing(
        self, conn: aiosqlite.Connection, run_id: str, fencing_token: int, now: dt.datetime
    ) -> None:
        lease_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
        if lease_row is None:
            raise StaleFenceError(f'No active lease for run {run_id!r}')
        lease = row_to_lease(lease_row)
        if lease.fencing_token != fencing_token or lease.expires_at <= now:
            raise StaleFenceError(
                f'Fencing token {fencing_token} is stale for run {run_id!r} (current={lease.fencing_token})'
            )

    async def _verify_quarantine_transition(
        self, conn: aiosqlite.Connection, run_id: str, target_status: RunState
    ) -> None:
        if target_status == 'quarantined':
            return
        quarantined = await self._conn_mgr.fetchone(
            conn,
            "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' LIMIT 1",
            (run_id,),
        )
        if quarantined is not None:
            raise QuarantinedInvocationError(
                f'Cannot transition run {run_id!r} to {target_status!r} while '
                f'{quarantined["invocation_key"]!r} is quarantined'
            )
