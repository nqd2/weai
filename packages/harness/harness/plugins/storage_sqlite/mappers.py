"""Datetime, JSON, SurfaceOp, and SQLite Row-to-dataclass mappers."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

import aiosqlite

from harness.seams.types import (
    Checkpoint,
    ConversationEngineBinding,
    LeaseRecord,
    MemoryEntry,
    RunBinding,
    RunStatus,
    SessionRecord,
    SurfaceOp,
    ToolInvocationRecord,
    ToolInvocationStatus,
    TurnEvent,
)


def utc_now() -> dt.datetime:
    """Return current timezone-aware UTC timestamp."""
    return dt.datetime.now(dt.UTC)


def format_dt(value: dt.datetime) -> str:
    """Normalize and format datetime as UTC ISO-8601 string."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).isoformat()


def parse_dt(value: str) -> dt.datetime:
    """Parse ISO-8601 string into timezone-aware UTC datetime."""
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def json_default(value: Any) -> Any:
    """Fallback JSON encoder for datetimes, mappings, tuples, and sets."""
    if isinstance(value, dt.datetime):
        return format_dt(value)
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


def dumps(value: Any) -> str:
    """Serialize value deterministically to compact UTF-8 JSON."""
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, default=json_default)


def loads(raw: str | None, default: Any = None) -> Any:
    """Deserialize JSON text or return default when None."""
    if raw is None:
        return default
    return json.loads(raw)


def serialize_surface_op(surface_op: SurfaceOp | None) -> str | None:
    """Validate and serialize an optional SurfaceOp."""
    if surface_op is None:
        return None
    if surface_op.op != 'replace':
        raise ValueError(f'Unsupported SurfaceOp: {surface_op.op!r}')
    if surface_op.start_seq < 0 or surface_op.end_seq < surface_op.start_seq:
        raise ValueError(f'Invalid SurfaceOp range: {surface_op.start_seq}..{surface_op.end_seq}')
    return dumps(
        {
            'op': surface_op.op,
            'start_seq': surface_op.start_seq,
            'end_seq': surface_op.end_seq,
            'summary': surface_op.summary,
        }
    )


def parse_surface_op(raw: str | None) -> SurfaceOp | None:
    """Deserialize an optional SurfaceOp JSON payload."""
    if raw is None:
        return None
    data = json.loads(raw)
    return SurfaceOp(
        op=data['op'],
        start_seq=int(data['start_seq']),
        end_seq=int(data['end_seq']),
        summary=str(data.get('summary', '')),
    )


def row_to_session(row: aiosqlite.Row) -> SessionRecord:
    """Map a sessions table row to SessionRecord."""
    return SessionRecord(
        session_id=row['session_id'],
        owner_id=row['owner_id'],
        binding=ConversationEngineBinding(
            engine_type=row['engine_type'],
            engine_version=row['engine_version'],
        ),
        created_at=parse_dt(row['created_at']),
        metadata=loads(row['metadata_json'], {}),
    )


def row_to_run_binding(row: aiosqlite.Row) -> RunBinding:
    """Map run or checkpoint binding columns to RunBinding."""
    return RunBinding(
        engine_type=row['engine_type'],
        engine_version=row['engine_version'],
        engine_run_id=row['engine_run_id'],
        engine_thread_id=row['engine_thread_id'],
        tool_contract_version=row['tool_contract_version'],
        skill_snapshot_version=row['skill_snapshot_version'],
    )


def row_to_run_status(row: aiosqlite.Row) -> RunStatus:
    """Map a runs table row to RunStatus."""
    return RunStatus(
        run_id=row['run_id'],
        session_id=row['session_id'],
        owner_id=row['owner_id'],
        status=row['status'],
        binding=row_to_run_binding(row),
        latest_sequence=int(row['latest_sequence']),
        checkpoint_version=int(row['checkpoint_version']),
        idempotency_key=row['idempotency_key'],
        cancel_requested=bool(row['cancel_requested']),
        error=row['error'],
        updated_at=parse_dt(row['updated_at']),
    )


def row_to_event(row: aiosqlite.Row) -> TurnEvent:
    """Map an events table row to TurnEvent."""
    return TurnEvent(
        event_id=row['event_id'],
        run_id=row['run_id'],
        session_id=row['session_id'],
        sequence=int(row['sequence']),
        kind=row['kind'],
        payload=loads(row['payload_json'], {}),
        created_at=parse_dt(row['created_at']),
        surface_op=parse_surface_op(row['surface_op_json']),
    )


def row_to_checkpoint(row: aiosqlite.Row) -> Checkpoint:
    """Map a checkpoints table row to Checkpoint."""
    return Checkpoint(
        run_id=row['run_id'],
        session_id=row['session_id'],
        version=int(row['version']),
        sequence=int(row['sequence']),
        binding=row_to_run_binding(row),
        state=loads(row['state_json'], {}),
        created_at=parse_dt(row['created_at']),
    )


def row_to_tool_invocation(row: aiosqlite.Row) -> ToolInvocationRecord:
    """Map a tool_invocations table row to ToolInvocationRecord."""
    status: ToolInvocationStatus = row['status']
    return ToolInvocationRecord(
        invocation_key=row['invocation_key'],
        run_id=row['run_id'],
        call_id=row['call_id'],
        tool_name=row['tool_name'],
        status=status,
        arguments_hash=row['arguments_hash'],
        idempotency_key=row['idempotency_key'],
        result=loads(row['result_json'], None),
        error=row['error'],
        artifact_id=row['artifact_id'],
        created_at=parse_dt(row['created_at']),
        updated_at=parse_dt(row['updated_at']),
    )


def row_to_lease(row: aiosqlite.Row) -> LeaseRecord:
    """Map a leases table row to LeaseRecord."""
    return LeaseRecord(
        run_id=row['run_id'],
        owner_token=row['owner_token'],
        fencing_token=int(row['fencing_token']),
        expires_at=parse_dt(row['expires_at']),
    )


def row_to_memory(row: aiosqlite.Row) -> MemoryEntry:
    """Map a memories table row to MemoryEntry."""
    return MemoryEntry(
        memory_id=row['memory_id'],
        owner_id=row['owner_id'],
        namespace=row['namespace'],
        key=row['key'],
        content=row['content'],
        tags=tuple(loads(row['tags_json'], ())),
        metadata=loads(row['metadata_json'], {}),
        created_at=parse_dt(row['created_at']),
        updated_at=parse_dt(row['updated_at']),
    )
