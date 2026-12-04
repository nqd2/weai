"""Durable event log, contiguous gap detection, and SurfaceOp projection repository."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import aiosqlite

from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    RunNotFoundError,
    StorageAccessError,
)
from harness.plugins.storage_sqlite.mappers import (
    dumps,
    format_dt,
    row_to_checkpoint,
    row_to_event,
    row_to_run_status,
    serialize_surface_op,
    utc_now,
)
from harness.seams.storage import SurfaceView
from harness.seams.types import Checkpoint, EventPage, RunStatus, SurfaceOp, TurnEvent


def collect_contiguous_events(
    events: list[TurnEvent],
    *,
    after_sequence: int,
    latest_sequence: int,
    limit: int,
) -> tuple[tuple[TurnEvent, ...], bool]:
    """Collect strictly contiguous events after after_sequence and report any sequence gap."""
    if after_sequence > latest_sequence:
        return (), True
    if not events:
        return (), after_sequence < latest_sequence

    contiguous: list[TurnEvent] = []
    expected = after_sequence + 1
    gap_detected = False
    for event in events:
        if event.sequence != expected:
            gap_detected = True
            break
        contiguous.append(event)
        expected += 1

    if not gap_detected and len(events) < limit and events[-1].sequence < latest_sequence:
        gap_detected = True
    return tuple(contiguous), gap_detected


def is_shadowed(sequence: int, replacements: Sequence[tuple[int, SurfaceOp]]) -> bool:
    """Return True when sequence falls inside an earlier SurfaceOp replacement range."""
    for op_seq, op in replacements:
        if sequence != op_seq and op.start_seq <= sequence <= op.end_seq:
            return True
    return False


class EventsSurfaceRepository:
    """Manages durable append-only events, gap-aware replay, and SurfaceOp projection."""

    def __init__(self, conn_mgr: SqliteConnectionManager) -> None:
        self._conn_mgr = conn_mgr

    async def append_event(
        self,
        run_id: str,
        *,
        session_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        event_id: str | None = None,
        surface_op: SurfaceOp | None = None,
    ) -> TurnEvent:
        """Persist an event with a monotonically increasing per-run sequence."""
        serialized_op = serialize_surface_op(surface_op)

        async def _tx(conn: aiosqlite.Connection) -> TurnEvent:
            run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')
            if run_row['session_id'] != session_id:
                raise BindingMismatchError(f'Run {run_id!r} belongs to session {run_row["session_id"]!r}')

            if event_id is not None:
                dup = await self._conn_mgr.fetchone(conn, 'SELECT * FROM events WHERE event_id = ?', (event_id,))
                if dup is not None:
                    if dup['run_id'] != run_id:
                        raise IdempotencyConflictError(f'Event id {event_id!r} belongs to another run')
                    return row_to_event(dup)

            max_row = await self._conn_mgr.fetchone(
                conn, 'SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM events WHERE run_id = ?', (run_id,)
            )
            max_seq = int(max_row['max_seq']) if max_row is not None else 0
            next_seq = max(int(run_row['latest_sequence']), max_seq) + 1
            actual_event_id = event_id or uuid.uuid4().hex
            now = utc_now()
            body = dict(payload or {})
            await conn.execute(
                """
                INSERT INTO events (
                    event_id, run_id, session_id, sequence, kind, payload_json, surface_op_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (actual_event_id, run_id, session_id, next_seq, kind, dumps(body), serialized_op, format_dt(now)),
            )
            await conn.execute(
                'UPDATE runs SET latest_sequence = ?, updated_at = ? WHERE run_id = ?',
                (next_seq, format_dt(now), run_id),
            )
            return TurnEvent(
                event_id=actual_event_id,
                run_id=run_id,
                session_id=session_id,
                sequence=next_seq,
                kind=kind,
                payload=body,
                created_at=now,
                surface_op=surface_op,
            )

        return await self._conn_mgr.run_write(_tx)

    async def list_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 200,
        owner_id: str | None = None,
    ) -> EventPage:
        """Replay events strictly after after_sequence and flag any sequence gap."""
        if after_sequence < 0:
            raise ValueError('after_sequence must be >= 0')
        if limit < 1:
            raise ValueError('limit must be >= 1')

        conn = await self._conn_mgr.ensure_conn()
        run_row = await self._conn_mgr.fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')
        if owner_id is not None and run_row['owner_id'] != owner_id:
            raise StorageAccessError(f'Run {run_id!r} is owned by another principal')

        rows = await self._conn_mgr.fetchall(
            conn,
            'SELECT * FROM events WHERE run_id = ? AND sequence > ? ORDER BY sequence ASC LIMIT ?',
            (run_id, after_sequence, limit),
        )
        events = [row_to_event(row) for row in rows]
        latest_sequence = int(run_row['latest_sequence'])
        contiguous, gap_detected = collect_contiguous_events(
            events,
            after_sequence=after_sequence,
            latest_sequence=latest_sequence,
            limit=limit,
        )
        next_after = contiguous[-1].sequence if contiguous else after_sequence
        if not gap_detected:
            return EventPage(
                events=contiguous,
                snapshot_required=False,
                gap_detected=False,
                snapshot=None,
                next_after_sequence=next_after,
            )

        snapshot = await self._load_snapshot(conn, run_id, run_row)
        return EventPage(
            events=contiguous,
            snapshot_required=True,
            gap_detected=True,
            snapshot=snapshot,
            next_after_sequence=next_after,
        )

    async def _load_snapshot(
        self, conn: aiosqlite.Connection, run_id: str, run_row: aiosqlite.Row
    ) -> Checkpoint | RunStatus:
        cp_row = await self._conn_mgr.fetchone(
            conn, 'SELECT * FROM checkpoints WHERE run_id = ? ORDER BY version DESC LIMIT 1', (run_id,)
        )
        if cp_row is not None:
            return row_to_checkpoint(cp_row)
        return row_to_run_status(run_row)

    async def project_surface(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> SurfaceView:
        """Apply lossless SurfaceOp replacements over the immutable event log."""
        if after_sequence < 0:
            raise ValueError('after_sequence must be >= 0')
        if limit < 1:
            raise ValueError('limit must be >= 1')

        conn = await self._conn_mgr.ensure_conn()
        run_row = await self._conn_mgr.fetchone(conn, 'SELECT 1 FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')

        rows = await self._conn_mgr.fetchall(
            conn, 'SELECT * FROM events WHERE run_id = ? ORDER BY sequence ASC', (run_id,)
        )
        all_events = [row_to_event(row) for row in rows]
        replacements = [
            (event.sequence, event.surface_op)
            for event in all_events
            if event.surface_op is not None and event.surface_op.op == 'replace'
        ]
        visible: list[TurnEvent] = []
        for event in all_events:
            if event.sequence <= after_sequence:
                continue
            if is_shadowed(event.sequence, replacements):
                continue
            visible.append(event)
            if len(visible) >= limit:
                break
        return SurfaceView(
            run_id=run_id,
            events=tuple(visible),
            replaced_ranges=tuple(op for _, op in replacements),
        )
