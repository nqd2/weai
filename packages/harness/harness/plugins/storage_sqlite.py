"""SQLite WAL-mode StorageService plugin for sessions, runs, events, checkpoints, leases, and memory."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

import aiosqlite

from harness.kernel.service import ServiceKey
from harness.seams.storage import STORAGE_SERVICE, StorageService, SurfaceView
from harness.seams.types import (
    Checkpoint,
    ConversationEngineBinding,
    EventPage,
    LeaseRecord,
    MemoryEntry,
    RunBinding,
    RunState,
    RunStatus,
    SessionRecord,
    SurfaceOp,
    ToolInvocationRecord,
    ToolInvocationStatus,
    TurnEvent,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

T = TypeVar('T')

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    engine_type TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    status TEXT NOT NULL,
    engine_type TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    engine_run_id TEXT NOT NULL,
    engine_thread_id TEXT NOT NULL,
    tool_contract_version TEXT NOT NULL,
    skill_snapshot_version TEXT NOT NULL,
    latest_sequence INTEGER NOT NULL DEFAULT 0,
    checkpoint_version INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT UNIQUE,
    request_hash TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    surface_op_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, sequence)
);
CREATE INDEX IF NOT EXISTS idx_events_run_seq ON events(run_id, sequence);

CREATE TABLE IF NOT EXISTS checkpoints (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    engine_type TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    engine_run_id TEXT NOT NULL,
    engine_thread_id TEXT NOT NULL,
    tool_contract_version TEXT NOT NULL,
    skill_snapshot_version TEXT NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, version)
);

CREATE TABLE IF NOT EXISTS tool_invocations (
    invocation_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    status TEXT NOT NULL,
    arguments_hash TEXT NOT NULL,
    idempotency_key TEXT,
    result_json TEXT,
    error TEXT,
    artifact_id TEXT,
    reconciled_by TEXT,
    reconciled_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, call_id)
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_run_status ON tool_invocations(run_id, status);

CREATE TABLE IF NOT EXISTS leases (
    run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    owner_token TEXT NOT NULL,
    fencing_token INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_owner_ns ON memories(owner_id, namespace);
"""

class StorageError(RuntimeError):
    """Base error raised by SqliteStorageStore."""


class StorageAccessError(StorageError, PermissionError):
    """Raised when an owner_id does not match the persisted resource owner."""


class SessionNotFoundError(StorageError, KeyError):
    """Raised when referencing a session_id that does not exist."""


class RunNotFoundError(StorageError, KeyError):
    """Raised when referencing a run_id that does not exist."""


class BindingMismatchError(StorageError, ValueError):
    """Raised when a ConversationEngineBinding or RunBinding conflicts with persisted state."""


class IdempotencyConflictError(StorageError, ValueError):
    """Raised when an idempotency key or unique invocation key is reused with different inputs."""


class QuarantinedInvocationError(StorageError):
    """Raised when execution or transition is blocked by an outcome_unknown tool invocation."""


class LeaseConflictError(StorageError):
    """Raised when attempting to acquire a lease currently held by another active owner."""


class StaleFenceError(StorageError):
    """Raised when a lease heartbeat or status update carries an expired or stale fencing token."""


@dataclass(frozen=True, slots=True)
class SqliteStorageConfig:
    """Configuration for SqliteStoragePlugin."""

    db_path: str | Path = '.harness/state.sqlite3'
    busy_timeout_ms: int = 5000


def _resolve_config(config: Any) -> SqliteStorageConfig:
    if config is None:
        return SqliteStorageConfig()
    if isinstance(config, SqliteStorageConfig):
        return config
    if isinstance(config, (str, Path)):
        return SqliteStorageConfig(db_path=config)
    if isinstance(config, Mapping):
        raw_path = config.get('db_path', config.get('path', '.harness/state.sqlite3'))
        timeout = int(config.get('busy_timeout_ms', 5000))
        return SqliteStorageConfig(db_path=raw_path, busy_timeout_ms=timeout)
    raise TypeError(f'Unsupported SqliteStoragePlugin config: {type(config).__name__}')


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


def _json_default(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return _format_dt(value)
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, default=_json_default)


def _loads(raw: str | None, default: Any = None) -> Any:
    if raw is None:
        return default
    return json.loads(raw)


def _serialize_surface_op(surface_op: SurfaceOp | None) -> str | None:
    if surface_op is None:
        return None
    if surface_op.op != 'replace':
        raise ValueError(f'Unsupported SurfaceOp: {surface_op.op!r}')
    if surface_op.start_seq < 0 or surface_op.end_seq < surface_op.start_seq:
        raise ValueError(f'Invalid SurfaceOp range: {surface_op.start_seq}..{surface_op.end_seq}')
    return _dumps(
        {
            'op': surface_op.op,
            'start_seq': surface_op.start_seq,
            'end_seq': surface_op.end_seq,
            'summary': surface_op.summary,
        }
    )


def _parse_surface_op(raw: str | None) -> SurfaceOp | None:
    if raw is None:
        return None
    data = json.loads(raw)
    return SurfaceOp(
        op=data['op'],
        start_seq=int(data['start_seq']),
        end_seq=int(data['end_seq']),
        summary=str(data.get('summary', '')),
    )


def _row_to_session(row: aiosqlite.Row) -> SessionRecord:
    return SessionRecord(
        session_id=row['session_id'],
        owner_id=row['owner_id'],
        binding=ConversationEngineBinding(
            engine_type=row['engine_type'],
            engine_version=row['engine_version'],
        ),
        created_at=_parse_dt(row['created_at']),
        metadata=_loads(row['metadata_json'], {}),
    )


def _row_to_run_binding(row: aiosqlite.Row) -> RunBinding:
    return RunBinding(
        engine_type=row['engine_type'],
        engine_version=row['engine_version'],
        engine_run_id=row['engine_run_id'],
        engine_thread_id=row['engine_thread_id'],
        tool_contract_version=row['tool_contract_version'],
        skill_snapshot_version=row['skill_snapshot_version'],
    )


def _row_to_run_status(row: aiosqlite.Row) -> RunStatus:
    return RunStatus(
        run_id=row['run_id'],
        session_id=row['session_id'],
        owner_id=row['owner_id'],
        status=row['status'],
        binding=_row_to_run_binding(row),
        latest_sequence=int(row['latest_sequence']),
        checkpoint_version=int(row['checkpoint_version']),
        idempotency_key=row['idempotency_key'],
        cancel_requested=bool(row['cancel_requested']),
        error=row['error'],
        updated_at=_parse_dt(row['updated_at']),
    )


def _row_to_event(row: aiosqlite.Row) -> TurnEvent:
    return TurnEvent(
        event_id=row['event_id'],
        run_id=row['run_id'],
        session_id=row['session_id'],
        sequence=int(row['sequence']),
        kind=row['kind'],
        payload=_loads(row['payload_json'], {}),
        created_at=_parse_dt(row['created_at']),
        surface_op=_parse_surface_op(row['surface_op_json']),
    )


def _row_to_checkpoint(row: aiosqlite.Row) -> Checkpoint:
    return Checkpoint(
        run_id=row['run_id'],
        session_id=row['session_id'],
        version=int(row['version']),
        sequence=int(row['sequence']),
        binding=_row_to_run_binding(row),
        state=_loads(row['state_json'], {}),
        created_at=_parse_dt(row['created_at']),
    )


def _row_to_tool_invocation(row: aiosqlite.Row) -> ToolInvocationRecord:
    status: ToolInvocationStatus = row['status']
    return ToolInvocationRecord(
        invocation_key=row['invocation_key'],
        run_id=row['run_id'],
        call_id=row['call_id'],
        tool_name=row['tool_name'],
        status=status,
        arguments_hash=row['arguments_hash'],
        idempotency_key=row['idempotency_key'],
        result=_loads(row['result_json'], None),
        error=row['error'],
        artifact_id=row['artifact_id'],
        created_at=_parse_dt(row['created_at']),
        updated_at=_parse_dt(row['updated_at']),
    )


def _row_to_lease(row: aiosqlite.Row) -> LeaseRecord:
    return LeaseRecord(
        run_id=row['run_id'],
        owner_token=row['owner_token'],
        fencing_token=int(row['fencing_token']),
        expires_at=_parse_dt(row['expires_at']),
    )


def _row_to_memory(row: aiosqlite.Row) -> MemoryEntry:
    return MemoryEntry(
        memory_id=row['memory_id'],
        owner_id=row['owner_id'],
        namespace=row['namespace'],
        key=row['key'],
        content=row['content'],
        tags=tuple(_loads(row['tags_json'], ())),
        metadata=_loads(row['metadata_json'], {}),
        created_at=_parse_dt(row['created_at']),
        updated_at=_parse_dt(row['updated_at']),
    )


def _collect_contiguous_events(
    events: list[TurnEvent],
    *,
    after_sequence: int,
    latest_sequence: int,
    limit: int,
) -> tuple[tuple[TurnEvent, ...], bool]:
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


class SqliteStorageStore:
    """Async SQLite WAL implementation of the StorageService seam."""

    def __init__(self, db_path: str | Path = '.harness/state.sqlite3', *, busy_timeout_ms: int = 5000) -> None:
        self._raw_path = str(db_path)
        self._busy_timeout_ms = busy_timeout_ms
        self._conn: aiosqlite.Connection | None = None
        self._init_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open the SQLite connection, enable WAL mode, and create normalized tables."""
        await self._ensure_conn()

    async def close(self) -> None:
        """Close the underlying SQLite connection if open."""
        async with self._init_lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                await conn.close()

    async def _ensure_conn(self) -> aiosqlite.Connection:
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
            await conn.executescript(_SCHEMA_SQL)
            self._conn = conn
            return conn

    async def _run_write(self, fn: Callable[[aiosqlite.Connection], Awaitable[T]]) -> T:
        conn = await self._ensure_conn()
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

    async def _fetchone(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> aiosqlite.Row | None:
        cursor = await conn.execute(sql, params)
        try:
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def _fetchall(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> list[aiosqlite.Row]:
        cursor = await conn.execute(sql, params)
        try:
            rows = await cursor.fetchall()
            return list(rows)
        finally:
            await cursor.close()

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
            row = await self._fetchone(conn, 'SELECT * FROM sessions WHERE session_id = ?', (session_id,))
            if row is not None:
                existing = _row_to_session(row)
                if existing.owner_id != owner_id:
                    raise StorageAccessError(f'Session {session_id!r} is owned by another principal')
                if existing.binding != binding:
                    raise BindingMismatchError(
                        f'Session {session_id!r} bound to {existing.binding}, got {binding}'
                    )
                return existing

            now = _utc_now()
            meta = dict(metadata or {})
            await conn.execute(
                """
                INSERT INTO sessions (session_id, owner_id, engine_type, engine_version, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, owner_id, binding.engine_type, binding.engine_version, _dumps(meta), _format_dt(now)),
            )
            return SessionRecord(
                session_id=session_id,
                owner_id=owner_id,
                binding=binding,
                created_at=now,
                metadata=meta,
            )

        return await self._run_write(_tx)

    async def list_sessions(
        self,
        owner_id: str,
        *,
        limit: int = 100,
    ) -> tuple[SessionRecord, ...]:
        """List persisted sessions owned by ``owner_id`` ordered newest first."""
        if limit < 1:
            raise ValueError('limit must be >= 1')
        conn = await self._ensure_conn()
        rows = await self._fetchall(
            conn,
            'SELECT * FROM sessions WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?',
            (owner_id, limit),
        )
        return tuple(_row_to_session(row) for row in rows)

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
            existing_idem = await self._fetchone(
                conn, 'SELECT * FROM runs WHERE idempotency_key = ?', (idempotency_key,)
            )
            if existing_idem is not None:
                return _validate_idempotent_run(
                    existing_idem,
                    session_id=session_id,
                    owner_id=owner_id,
                    binding=binding,
                    request_hash=request_hash,
                )

            existing_id = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if existing_id is not None:
                raise IdempotencyConflictError(f'Run {run_id!r} already exists with a different idempotency_key')

            session_row = await self._fetchone(conn, 'SELECT * FROM sessions WHERE session_id = ?', (session_id,))
            if session_row is None:
                raise SessionNotFoundError(f'Session {session_id!r} not found')
            session = _row_to_session(session_row)
            if session.owner_id != owner_id:
                raise StorageAccessError(f'Session {session_id!r} is owned by another principal')
            if not binding.matches_conversation(session.binding):
                raise BindingMismatchError(
                    f'RunBinding {binding.engine_type}:{binding.engine_version} mismatches '
                    f'session binding {session.binding.engine_type}:{session.binding.engine_version}'
                )

            now = _utc_now()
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
                    _format_dt(now),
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

        return await self._run_write(_tx)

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
        serialized_op = _serialize_surface_op(surface_op)

        async def _tx(conn: aiosqlite.Connection) -> TurnEvent:
            run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')
            if run_row['session_id'] != session_id:
                raise BindingMismatchError(f'Run {run_id!r} belongs to session {run_row["session_id"]!r}')

            if event_id is not None:
                dup = await self._fetchone(conn, 'SELECT * FROM events WHERE event_id = ?', (event_id,))
                if dup is not None:
                    if dup['run_id'] != run_id:
                        raise IdempotencyConflictError(f'Event id {event_id!r} belongs to another run')
                    return _row_to_event(dup)

            max_row = await self._fetchone(
                conn, 'SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM events WHERE run_id = ?', (run_id,)
            )
            max_seq = int(max_row['max_seq']) if max_row is not None else 0
            next_seq = max(int(run_row['latest_sequence']), max_seq) + 1
            actual_event_id = event_id or uuid.uuid4().hex
            now = _utc_now()
            body = dict(payload or {})
            await conn.execute(
                """
                INSERT INTO events (
                    event_id, run_id, session_id, sequence, kind, payload_json, surface_op_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (actual_event_id, run_id, session_id, next_seq, kind, _dumps(body), serialized_op, _format_dt(now)),
            )
            await conn.execute(
                'UPDATE runs SET latest_sequence = ?, updated_at = ? WHERE run_id = ?',
                (next_seq, _format_dt(now), run_id),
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

        return await self._run_write(_tx)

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

        conn = await self._ensure_conn()
        run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')
        if owner_id is not None and run_row['owner_id'] != owner_id:
            raise StorageAccessError(f'Run {run_id!r} is owned by another principal')

        rows = await self._fetchall(
            conn,
            'SELECT * FROM events WHERE run_id = ? AND sequence > ? ORDER BY sequence ASC LIMIT ?',
            (run_id, after_sequence, limit),
        )
        events = [_row_to_event(row) for row in rows]
        latest_sequence = int(run_row['latest_sequence'])
        contiguous, gap_detected = _collect_contiguous_events(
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
        cp_row = await self._fetchone(
            conn, 'SELECT * FROM checkpoints WHERE run_id = ? ORDER BY version DESC LIMIT 1', (run_id,)
        )
        if cp_row is not None:
            return _row_to_checkpoint(cp_row)
        return _row_to_run_status(run_row)

    async def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Persist a versioned checkpoint bound to a specific RunBinding."""

        async def _tx(conn: aiosqlite.Connection) -> Checkpoint:
            run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (checkpoint.run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {checkpoint.run_id!r} not found')
            if run_row['session_id'] != checkpoint.session_id:
                raise BindingMismatchError(f'Checkpoint session {checkpoint.session_id!r} mismatches run session')
            run_binding = _row_to_run_binding(run_row)
            if checkpoint.binding != run_binding:
                raise BindingMismatchError('Checkpoint RunBinding mismatches persisted RunBinding')

            existing = await self._fetchone(
                conn,
                'SELECT * FROM checkpoints WHERE run_id = ? AND version = ?',
                (checkpoint.run_id, checkpoint.version),
            )
            if existing is not None:
                parsed = _row_to_checkpoint(existing)
                if parsed.sequence == checkpoint.sequence and dict(parsed.state) == dict(checkpoint.state):
                    return parsed
                raise IdempotencyConflictError(
                    f'Checkpoint {checkpoint.run_id!r} v{checkpoint.version} already exists with different content'
                )

            now = _utc_now()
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
                    _dumps(dict(checkpoint.state)),
                    _format_dt(checkpoint.created_at),
                ),
            )
            await conn.execute(
                """
                UPDATE runs
                SET checkpoint_version = MAX(checkpoint_version, ?), updated_at = ?
                WHERE run_id = ?
                """,
                (checkpoint.version, _format_dt(now), checkpoint.run_id),
            )
            return checkpoint

        return await self._run_write(_tx)

    async def load_checkpoint(
        self,
        run_id: str,
        *,
        expected_binding: RunBinding | None = None,
    ) -> Checkpoint | None:
        """Load the latest checkpoint for run_id, rejecting mismatched bindings."""
        conn = await self._ensure_conn()
        row = await self._fetchone(
            conn, 'SELECT * FROM checkpoints WHERE run_id = ? ORDER BY version DESC LIMIT 1', (run_id,)
        )
        if row is None:
            return None
        checkpoint = _row_to_checkpoint(row)
        if expected_binding is not None and checkpoint.binding != expected_binding:
            raise BindingMismatchError(
                f'Checkpoint binding {checkpoint.binding} does not match expected {expected_binding}'
            )
        return checkpoint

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
            run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            existing = await self._fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if existing is not None:
                record = _row_to_tool_invocation(existing)
                if record.tool_name != tool_name or record.arguments_hash != arguments_hash:
                    raise IdempotencyConflictError(
                        f'Tool invocation {invocation_key!r} already exists with different tool/arguments'
                    )
                return record

            quarantined = await self._fetchone(
                conn,
                "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' LIMIT 1",
                (run_id,),
            )
            if quarantined is not None:
                raise QuarantinedInvocationError(
                    f'Run {run_id!r} has quarantined invocation {quarantined["invocation_key"]!r}'
                )

            now = _utc_now()
            now_str = _format_dt(now)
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

        return await self._run_write(_tx)

    async def complete_tool_invocation(
        self,
        invocation_key: str,
        *,
        result: Any = None,
        artifact_id: str | None = None,
    ) -> ToolInvocationRecord:
        """Mark a claimed tool invocation as completed."""

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            row = await self._fetchone(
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

            now = _utc_now()
            result_json = _dumps(result) if result is not None else None
            await conn.execute(
                """
                UPDATE tool_invocations
                SET status = 'completed', result_json = ?, artifact_id = ?, error = NULL, updated_at = ?
                WHERE invocation_key = ?
                """,
                (result_json, artifact_id, _format_dt(now), invocation_key),
            )
            updated = await self._fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return _row_to_tool_invocation(updated)

        return await self._run_write(_tx)

    async def fail_tool_invocation(
        self,
        invocation_key: str,
        *,
        error: str,
        uncertain: bool = False,
    ) -> ToolInvocationRecord:
        """Mark a tool invocation as failed, or quarantine as outcome_unknown when uncertain."""

        async def _tx(conn: aiosqlite.Connection) -> ToolInvocationRecord:
            row = await self._fetchone(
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

            now_str = _format_dt(_utc_now())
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
            updated = await self._fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return _row_to_tool_invocation(updated)

        return await self._run_write(_tx)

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
            row = await self._fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            if row is None:
                raise KeyError(f'Tool invocation {invocation_key!r} not found')
            if row['status'] != 'outcome_unknown':
                raise IdempotencyConflictError(
                    f'Tool invocation {invocation_key!r} is {row["status"]!r}, not outcome_unknown'
                )

            now_str = _format_dt(_utc_now())
            result_json = _dumps(result) if result is not None else None
            await conn.execute(
                """
                UPDATE tool_invocations
                SET status = ?, result_json = ?, error = ?, reconciled_by = ?, reconciled_at = ?, updated_at = ?
                WHERE invocation_key = ?
                """,
                (resolution, result_json, error, reconciled_by, now_str, now_str, invocation_key),
            )
            remaining = await self._fetchone(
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
            updated = await self._fetchone(
                conn, 'SELECT * FROM tool_invocations WHERE invocation_key = ?', (invocation_key,)
            )
            assert updated is not None
            return _row_to_tool_invocation(updated)

        return await self._run_write(_tx)

    async def list_quarantined_invocations(
        self,
        run_id: str,
        *,
        owner_id: str | None = None,
    ) -> tuple[ToolInvocationRecord, ...]:
        """List quarantined ``outcome_unknown`` tool invocations for ``run_id``."""
        conn = await self._ensure_conn()
        run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')
        if owner_id is not None and run_row['owner_id'] != owner_id:
            raise StorageAccessError(f'Run {run_id!r} is owned by another principal')
        rows = await self._fetchall(
            conn,
            "SELECT * FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' ORDER BY created_at ASC",
            (run_id,),
        )
        return tuple(_row_to_tool_invocation(row) for row in rows)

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

        conn = await self._ensure_conn()
        run_row = await self._fetchone(conn, 'SELECT 1 FROM runs WHERE run_id = ?', (run_id,))
        if run_row is None:
            raise RunNotFoundError(f'Run {run_id!r} not found')

        rows = await self._fetchall(
            conn, 'SELECT * FROM events WHERE run_id = ? ORDER BY sequence ASC', (run_id,)
        )
        all_events = [_row_to_event(row) for row in rows]
        replacements = [
            (event.sequence, event.surface_op)
            for event in all_events
            if event.surface_op is not None and event.surface_op.op == 'replace'
        ]
        visible: list[TurnEvent] = []
        for event in all_events:
            if event.sequence <= after_sequence:
                continue
            if _is_shadowed(event.sequence, replacements):
                continue
            visible.append(event)
            if len(visible) >= limit:
                break
        return SurfaceView(
            run_id=run_id,
            events=tuple(visible),
            replaced_ranges=tuple(op for _, op in replacements),
        )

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
            run_row = await self._fetchone(conn, 'SELECT 1 FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            now = _utc_now()
            expires_at = now + dt.timedelta(seconds=ttl_seconds)
            existing_row = await self._fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
            if existing_row is None:
                fence = 1
                await conn.execute(
                    """
                    INSERT INTO leases (run_id, owner_token, fencing_token, expires_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (run_id, owner_token, fence, _format_dt(expires_at), _format_dt(now)),
                )
                return LeaseRecord(
                    run_id=run_id,
                    owner_token=owner_token,
                    fencing_token=fence,
                    expires_at=expires_at,
                )

            existing = _row_to_lease(existing_row)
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
                (owner_token, fence, _format_dt(expires_at), _format_dt(now), run_id),
            )
            return LeaseRecord(
                run_id=run_id,
                owner_token=owner_token,
                fencing_token=fence,
                expires_at=expires_at,
            )

        return await self._run_write(_tx)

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
            row = await self._fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
            if row is None:
                raise StaleFenceError(f'No active lease for run {run_id!r}')
            existing = _row_to_lease(row)
            now = _utc_now()
            if existing.owner_token != owner_token or existing.fencing_token != fencing_token:
                raise StaleFenceError(f'Stale lease heartbeat for run {run_id!r}')
            if existing.expires_at <= now:
                raise StaleFenceError(f'Lease for run {run_id!r} has already expired')

            expires_at = now + dt.timedelta(seconds=ttl_seconds)
            await conn.execute(
                'UPDATE leases SET expires_at = ?, updated_at = ? WHERE run_id = ? AND fencing_token = ?',
                (_format_dt(expires_at), _format_dt(now), run_id, fencing_token),
            )
            return LeaseRecord(
                run_id=run_id,
                owner_token=owner_token,
                fencing_token=fencing_token,
                expires_at=expires_at,
            )

        return await self._run_write(_tx)

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""

        async def _tx(conn: aiosqlite.Connection) -> MemoryEntry:
            existing = await self._fetchone(
                conn, 'SELECT owner_id, created_at FROM memories WHERE memory_id = ?', (entry.memory_id,)
            )
            now = _utc_now()
            if existing is not None:
                if existing['owner_id'] != entry.owner_id:
                    raise StorageAccessError(f'Memory {entry.memory_id!r} is owned by another principal')
                created_at = _parse_dt(existing['created_at'])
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
                        _dumps(list(entry.tags)),
                        _dumps(dict(entry.metadata)),
                        _format_dt(now),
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
                        _dumps(list(entry.tags)),
                        _dumps(dict(entry.metadata)),
                        _format_dt(created_at),
                        _format_dt(now),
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

        return await self._run_write(_tx)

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
        conn = await self._ensure_conn()
        sql = 'SELECT * FROM memories WHERE owner_id = ?'
        params: list[Any] = [owner_id]
        if namespace is not None:
            sql += ' AND namespace = ?'
            params.append(namespace)
        sql += ' ORDER BY updated_at DESC'
        rows = await self._fetchall(conn, sql, tuple(params))

        needle = query.lower() if query else None
        required_tags = set(tags)
        matches: list[MemoryEntry] = []
        for row in rows:
            entry = _row_to_memory(row)
            if _memory_matches(entry, needle=needle, required_tags=required_tags):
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

        return await self._run_write(_tx)

    async def get_run_status(self, run_id: str, *, owner_id: str | None = None) -> RunStatus | None:
        """Return owner-scoped run status, binding, checkpoint version, and latest sequence."""
        conn = await self._ensure_conn()
        row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
        if row is None:
            return None
        if owner_id is not None and row['owner_id'] != owner_id:
            return None
        return _row_to_run_status(row)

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
            run_row = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            if run_row is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')

            now = _utc_now()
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
                (status, next_cancel, next_error, _format_dt(now), run_id),
            )
            updated = await self._fetchone(conn, 'SELECT * FROM runs WHERE run_id = ?', (run_id,))
            assert updated is not None
            return _row_to_run_status(updated)

        return await self._run_write(_tx)

    async def _verify_fencing(
        self, conn: aiosqlite.Connection, run_id: str, fencing_token: int, now: dt.datetime
    ) -> None:
        lease_row = await self._fetchone(conn, 'SELECT * FROM leases WHERE run_id = ?', (run_id,))
        if lease_row is None:
            raise StaleFenceError(f'No active lease for run {run_id!r}')
        lease = _row_to_lease(lease_row)
        if lease.fencing_token != fencing_token or lease.expires_at <= now:
            raise StaleFenceError(
                f'Fencing token {fencing_token} is stale for run {run_id!r} (current={lease.fencing_token})'
            )

    async def _verify_quarantine_transition(
        self, conn: aiosqlite.Connection, run_id: str, target_status: RunState
    ) -> None:
        if target_status == 'quarantined':
            return
        quarantined = await self._fetchone(
            conn,
            "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown' LIMIT 1",
            (run_id,),
        )
        if quarantined is not None:
            raise QuarantinedInvocationError(
                f'Cannot transition run {run_id!r} to {target_status!r} while '
                f'{quarantined["invocation_key"]!r} is quarantined'
            )


def _validate_idempotent_run(
    row: aiosqlite.Row,
    *,
    session_id: str,
    owner_id: str,
    binding: RunBinding,
    request_hash: str,
) -> RunStatus:
    existing = _row_to_run_status(row)
    if existing.owner_id != owner_id or existing.session_id != session_id:
        raise IdempotencyConflictError('idempotency_key already bound to a different owner or session')
    if existing.binding != binding:
        raise BindingMismatchError('idempotency_key already bound to a different RunBinding')
    if row['request_hash'] != request_hash:
        raise IdempotencyConflictError('idempotency_key reused with a different request_hash')
    return existing


def _is_shadowed(sequence: int, replacements: Sequence[tuple[int, SurfaceOp]]) -> bool:
    for op_seq, op in replacements:
        if sequence != op_seq and op.start_seq <= sequence <= op.end_seq:
            return True
    return False


def _memory_matches(entry: MemoryEntry, *, needle: str | None, required_tags: set[str]) -> bool:
    if required_tags and not required_tags.issubset(entry.tags):
        return False
    if needle is None:
        return True
    return needle in entry.key.lower() or needle in entry.content.lower()


class SqliteStoragePlugin:
    """Plugin mounting SqliteStorageStore onto a Context under STORAGE_SERVICE."""

    name: str = 'storage-sqlite'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Initialize SQLite WAL storage, provide STORAGE_SERVICE, and close on scope dispose."""
        resolved = _resolve_config(config)
        store = SqliteStorageStore(resolved.db_path, busy_timeout_ms=resolved.busy_timeout_ms)
        await store.initialize()
        ctx.scope.effect(store.close)
        ctx.provide(STORAGE_SERVICE, store)


assert isinstance(SqliteStorageStore(':memory:'), StorageService)
