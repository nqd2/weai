"""Durable tool invocation ledger and quarantine reconciliation repository."""

from __future__ import annotations

from typing import Any, Literal

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import (
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    StorageAccessError,
)
from harness.plugins.storage_sqlite.mappers import (
    dumps,
    format_dt,
    row_to_tool_invocation,
    utc_now,
)
from harness.seams.types import ToolInvocationRecord, ToolInvocationStatus


class ToolLedgerRepository:
    """Manages atomic tool invocation claiming, completion, quarantine, and reconciliation."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def claim_tool_invocation(
        self,
        run_id: str,
        *,
        call_id: str,
        tool_name: str,
        arguments_hash: str,
        idempotency_key: str | None = None,
    ) -> ToolInvocationRecord:
        """Atomically claim or inspect an existing durable tool invocation record."""
        invocation_key = f'{run_id}:{call_id}'

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            existing = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if existing is not None:
                record = row_to_tool_invocation(existing)
                if record.tool_name != tool_name or record.arguments_hash != arguments_hash:
                    raise IdempotencyConflictError(
                        f'Tool invocation {invocation_key!r} already exists with different tool/arguments'
                    )
                return record

            quarantined = await self._conn_mgr.fetchone(
                conn,
                "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' LIMIT 1",
                (run_id,),
            )
            if quarantined is not None:
                raise QuarantinedInvocationError(
                    f'Run {run_id!r} has quarantined invocation {quarantined["invocation_key"]!r}'
                )

            now = utc_now()
            now_str = format_dt(now)
            await conn.execute(
                """
                INSERT INTO tool_invocations (
                    invocation_key, run_id, call_id, tool_name, status, arguments_hash,
                    idempotency_key, result_json, error, artifact_id,
                    reconciled_by, reconciled_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'claimed', ?, ?, NULL, NULL, NULL, NULL, NULL, ?, ?)
                """,
                (invocation_key, run_id, call_id, tool_name, arguments_hash, idempotency_key, now_str, now_str),
            )
            return ToolInvocationRecord(
                invocation_key=invocation_key,
                run_id=run_id,
                call_id=call_id,
                tool_name=tool_name,
                status='claimed',
                arguments_hash=arguments_hash,
                idempotency_key=idempotency_key,
                created_at=now,
                updated_at=now,
            )

        return await self._conn_mgr.run_write(_tx)

    async def complete_tool_invocation(
        self,
        invocation_key: str,
        *,
        result: Any = None,
        artifact_id: str | None = None,
    ) -> ToolInvocationRecord:
        """Mark a claimed tool invocation as completed."""

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            row = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if row is None:
                raise KeyError(f'Tool invocation {invocation_key!r} not found')
            if row['status'] == 'outcome_unknown':
                raise QuarantinedInvocationError(
                    f'Tool invocation {invocation_key!r} is quarantined and must be reconciled explicitly'
                )
            if row['status'] != 'claimed':
                raise IdempotencyConflictError(
                    f'Tool invocation {invocation_key!r} cannot complete from status {row["status"]!r}'
                )

            now = utc_now()
            result_json = dumps(result) if result is not None else None
            await conn.execute(
                """
                UPDATE tool_invocations
                SET status = 'completed', result_json = ?, artifact_id = ?, error = NULL, updated_at = ?
                WHERE invocation_key = ?
                """,
                (result_json, artifact_id, format_dt(now), invocation_key),
            )
            updated = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return row_to_tool_invocation(updated)

        return await self._conn_mgr.run_write(_tx)

    async def fail_tool_invocation(
        self,
        invocation_key: str,
        *,
        error: str,
        uncertain: bool = False,
    ) -> ToolInvocationRecord:
        """Mark a tool invocation as failed, or quarantine as outcome_unknown when uncertain."""

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            row = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if row is None:
                raise KeyError(f'Tool invocation {invocation_key!r} not found')
            if row['status'] == 'outcome_unknown':
                raise QuarantinedInvocationError(f'Tool invocation {invocation_key!r} is already quarantined')
            if row['status'] != 'claimed':
                raise IdempotencyConflictError(
                    f'Tool invocation {invocation_key!r} cannot fail from status {row["status"]!r}'
                )

            now_str = format_dt(utc_now())
            new_status: ToolInvocationStatus = 'outcome_unknown' if uncertain else 'failed'
            await conn.execute(
                """
                UPDATE tool_invocations
                SET status = ?, error = ?, updated_at = ?
                WHERE invocation_key = ?
                """,
                (new_status, error, now_str, invocation_key),
            )
            if uncertain:
                await conn.execute(
                    "UPDATE runs SET status = 'quarantined', error = ?, updated_at = ? WHERE run_id = ?",
                    (error, now_str, row['run_id']),
                )
            updated = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return row_to_tool_invocation(updated)

        return await self._conn_mgr.run_write(_tx)

    async def reconcile_tool_invocation(
        self,
        invocation_key: str,
        *,
        resolution: Literal['completed', 'failed'],
        result: Any = None,
        error: str | None = None,
        reconciled_by: str,
    ) -> ToolInvocationRecord:
        """Explicitly reconcile a quarantined outcome_unknown invocation."""
        if resolution not in ('completed', 'failed'):
            raise ValueError(f'Invalid reconciliation resolution: {resolution!r}')
        if not reconciled_by:
            raise ValueError('reconciled_by is required')

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            row = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if row is None:
                raise KeyError(f'Tool invocation {invocation_key!r} not found')
            if row['status'] != 'outcome_unknown':
                raise IdempotencyConflictError(
                    f'Tool invocation {invocation_key!r} is {row["status"]!r}, not outcome_unknown'
                )

            now_str = format_dt(utc_now())
            result_json = dumps(result) if result is not None else None
            await conn.execute(
                """
                UPDATE tool_invocations
                SET status = ?, result_json = ?, error = ?, reconciled_by = ?, reconciled_at = ?, updated_at = ?
                WHERE invocation_key = ?
                """,
                (resolution, result_json, error, reconciled_by, now_str, now_str, invocation_key),
            )
            remaining = await self._conn_mgr.fetchone(
                conn,
                "SELECT 1 FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' LIMIT 1",
                (row['run_id'],),
            )
            if remaining is None:
                await conn.execute(
                    """
                    UPDATE runs
                    SET status = 'recovering', error = NULL, updated_at = ?
                    WHERE run_id = ? AND status = 'quarantined'
                    """,
                    (now_str, row['run_id']),
                )
            updated = await self._conn_mgr.fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return row_to_tool_invocation(updated)

        return await self._conn_mgr.run_write(_tx)

    async def list_quarantined_invocations(
        self,
        run_id: str,
        *,
        owner_id: str | None = None,
    ) -> tuple[ToolInvocationRecord, ...]:
        """List quarantined ``outcome_unknown`` tool invocations for ``run_id``."""
        conn = await self._conn_mgr.ensure_conn()
        run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')
        if owner_id is not None and run_row['owner_id'] != owner_id:
            raise StorageAccessError(f'Run {run_id!r} is owned by another principal')
        rows = await self._conn_mgr.fetchall(
            conn,
            "SELECT * FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' ORDER BY created_at ASC",
            (run_id,),
        )
        return tuple(row_to_tool_invocation(row) for row in rows)
