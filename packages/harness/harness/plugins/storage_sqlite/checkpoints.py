"""Versioned checkpoint persistence repository for SqliteStorageStore."""

from __future__ import annotations

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    RunNotFoundError,
)
from harness.plugins.storage_sqlite.mappers import (
    dumps,
    format_dt,
    row_to_checkpoint,
    row_to_run_binding,
    utc_now,
)
from harness.seams.types import Checkpoint, RunBinding


class CheckpointsRepository:
    """Manages versioned checkpoint saving and RunBinding-checked loading."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Persist a versioned checkpoint bound to a specific RunBinding."""

        async def _tx(conn: aiosqlite.Connection) -> Checkpoint:
            run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (checkpoint.run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {checkpoint.run_id!r} not found')
            if run_row['session_id'] != checkpoint.session_id:
                raise BindingMismatchError(f'Checkpoint session {checkpoint.session_id!r} mismatches run session')
            run_binding = row_to_run_binding(run_row)
            if checkpoint.binding != run_binding:
                raise BindingMismatchError('Checkpoint RunBinding mismatches persisted RunBinding')

            existing = await self._conn_mgr.fetchone(
                conn,
                'SELECT * FROM checkpoints WHERE run_id = ? AND version = ?',
                (checkpoint.run_id, checkpoint.version),
            )
            if existing is not None:
                parsed = row_to_checkpoint(existing)
                if parsed.sequence == checkpoint.sequence and dict(parsed.state) == dict(checkpoint.state):
                    return parsed
                raise IdempotencyConflictError(
                    f'Checkpoint {checkpoint.run_id!r} v{checkpoint.version} already exists with different content'
                )

            now = utc_now()
            await conn.execute(
                """
                INSERT INTO checkpoints (
                    run_id, session_id, version, sequence, engine_type, engine_version,
                    engine_run_id, engine_thread_id, tool_contract_version, skill_snapshot_version,
                    state_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint.run_id,
                    checkpoint.session_id,
                    checkpoint.version,
                    checkpoint.sequence,
                    checkpoint.binding.engine_type,
                    checkpoint.binding.engine_version,
                    checkpoint.binding.engine_run_id,
                    checkpoint.binding.engine_thread_id,
                    checkpoint.binding.tool_contract_version,
                    checkpoint.binding.skill_snapshot_version,
                    dumps(dict(checkpoint.state)),
                    format_dt(checkpoint.created_at),
                ),
            )
            await conn.execute(
                """
                UPDATE runs
                SET checkpoint_version = MAX(checkpoint_version, ?), updated_at = ?
                WHERE run_id = ?
                """,
                (checkpoint.version, format_dt(now), checkpoint.run_id),
            )
            return checkpoint

        return await self._conn_mgr.run_write(_tx)

    async def load_checkpoint(
        self,
        run_id: str,
        *,
        expected_binding: RunBinding | None = None,
    ) -> Checkpoint | None:
        """Load the latest checkpoint for run_id, rejecting mismatched bindings."""
        conn = await self._conn_mgr.ensure_conn()
        row = await self._conn_mgr.fetchone(
            conn, 'SELECT * FROM checkpoints WHERE run_id = ? ORDER BY version DESC LIMIT 1', (run_id,)
        )
        if row is None:
            return None
        checkpoint = row_to_checkpoint(row)
        if expected_binding is not None and checkpoint.binding != expected_binding:
            raise BindingMismatchError(
                f'Checkpoint binding {checkpoint.binding} does not match expected {expected_binding}'
            )
        return checkpoint
