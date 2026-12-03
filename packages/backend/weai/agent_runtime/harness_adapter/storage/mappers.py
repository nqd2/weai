"""Row-to-harness type mappers, JSON helpers, and surface/event helpers."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from harness.seams.types import (
    Checkpoint,
    RunBinding,
    RunState,
    RunStatus,
    SurfaceOp,
    ToolInvocationRecord,
    ToolInvocationStatus,
    TurnEvent,
)

from ...models import (
    AgentCheckpoint,
    AgentEvent,
    AgentSession,
    AgentToolInvocation,
    AgentTurn,
    utcnow,
)


def _utc(value: dt.datetime | None) -> dt.datetime:
    if value is None:
        return utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dt.datetime):
        return _utc(value).isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    return str(value)


def _surface_op_to_dict(op: SurfaceOp | None) -> dict[str, Any] | None:
    if op is None:
        return None
    if op.op != 'replace':
        raise ValueError(f'Unsupported SurfaceOp: {op.op!r}')
    if op.start_seq < 0 or op.end_seq < op.start_seq:
        raise ValueError(f'Invalid SurfaceOp range: {op.start_seq}..{op.end_seq}')
    return {'op': op.op, 'start_seq': op.start_seq, 'end_seq': op.end_seq, 'summary': op.summary}


def _surface_op_from_payload(payload: Mapping[str, Any]) -> tuple[dict[str, Any], SurfaceOp | None]:
    raw_op = payload.get('__surface_op__')
    cleaned = {k: v for k, v in payload.items() if k != '__surface_op__'}
    if not isinstance(raw_op, Mapping):
        return cleaned, None
    return cleaned, SurfaceOp(
        op=raw_op.get('op', 'replace'),
        start_seq=int(raw_op['start_seq']),
        end_seq=int(raw_op['end_seq']),
        summary=str(raw_op.get('summary', '')),
    )


def _map_run_state_to_db(status: RunState, error: str | None) -> tuple[str, dict[str, Any] | None]:
    if status == 'quarantined':
        return 'paused', {'code': 'quarantined', 'harness_status': 'quarantined', 'message': error or ''}
    if status == 'recovering':
        err = {'code': 'recovering', 'harness_status': 'recovering', 'message': error} if error else None
        return 'interrupted', err
    if error is not None:
        return status, {'code': status, 'message': error}
    return status, None


def _map_db_status_to_run_state(turn: AgentTurn, *, has_unknown: bool = False) -> tuple[RunState, str | None]:
    err_dict = turn.error if isinstance(turn.error, dict) else None
    err_msg = err_dict.get('message') if err_dict else (str(turn.error) if turn.error is not None else None)
    if turn.status == 'paused':
        if has_unknown or (err_dict and err_dict.get('harness_status') == 'quarantined'):
            return 'quarantined', err_msg or None
        return 'waiting_approval', err_msg or None
    if turn.status == 'interrupted':
        return 'recovering', err_msg or None
    return turn.status, err_msg or None  # type: ignore[return-value]


def _turn_to_run_binding(turn: AgentTurn) -> RunBinding:
    return RunBinding(
        engine_type=turn.engine_type,
        engine_version=turn.engine_version,
        engine_run_id=turn.engine_run_id,
        engine_thread_id=turn.engine_thread_id,
        tool_contract_version=turn.tool_contract_version,
        skill_snapshot_version=turn.skill_snapshot_version,
    )


def _turn_to_run_status(turn: AgentTurn, session: AgentSession, *, has_unknown: bool = False) -> RunStatus:
    state, err = _map_db_status_to_run_state(turn, has_unknown=has_unknown)
    return RunStatus(
        run_id=turn.id,
        session_id=turn.session_id,
        owner_id=session.owner_id,
        status=state,
        binding=_turn_to_run_binding(turn),
        latest_sequence=max(0, turn.next_event_sequence - 1),
        checkpoint_version=turn.checkpoint_version,
        idempotency_key=turn.idempotency_key,
        cancel_requested=turn.cancel_requested,
        error=err,
        updated_at=_utc(turn.updated_at),
    )


def _event_to_turn_event(event: AgentEvent) -> TurnEvent:
    raw_payload = dict(event.payload) if isinstance(event.payload, Mapping) else {}
    cleaned_payload, surface_op = _surface_op_from_payload(raw_payload)
    return TurnEvent(
        event_id=event.id,
        run_id=event.turn_id,
        session_id=event.session_id,
        sequence=event.sequence,
        kind=event.event_type,
        payload=cleaned_payload,
        created_at=_utc(event.created_at),
        surface_op=surface_op,
    )


def _checkpoint_to_harness(cp: AgentCheckpoint, turn: AgentTurn) -> Checkpoint:
    data = dict(cp.data) if isinstance(cp.data, Mapping) else {}
    raw_binding = data.get('binding') or data.get('run_binding')
    if isinstance(raw_binding, Mapping):
        binding = RunBinding(
            engine_type=str(raw_binding['engine_type']),
            engine_version=str(raw_binding['engine_version']),
            engine_run_id=str(raw_binding['engine_run_id']),
            engine_thread_id=str(raw_binding['engine_thread_id']),
            tool_contract_version=str(raw_binding['tool_contract_version']),
            skill_snapshot_version=str(raw_binding['skill_snapshot_version']),
        )
    else:
        binding = _turn_to_run_binding(turn)
    state = data.get('state') if isinstance(data.get('state'), Mapping) else data
    return Checkpoint(
        run_id=cp.turn_id,
        session_id=cp.session_id,
        version=cp.version,
        sequence=int(data.get('sequence', max(0, turn.next_event_sequence - 1))),
        binding=binding,
        state=dict(state),
        created_at=_utc(cp.created_at),
    )


def _map_tool_status(inv: AgentToolInvocation) -> ToolInvocationStatus:
    if inv.status == 'running':
        return 'claimed'
    if inv.status == 'succeeded':
        return 'completed'
    if inv.status == 'outcome_unknown':
        return 'outcome_unknown'
    return 'failed'


def _invocation_to_record(inv: AgentToolInvocation) -> ToolInvocationRecord:
    args = inv.arguments if isinstance(inv.arguments, Mapping) else {}
    err_dict = inv.error if isinstance(inv.error, Mapping) else None
    err_str = str(err_dict.get('message', '')) if err_dict else None
    return ToolInvocationRecord(
        invocation_key=f'{inv.turn_id}:{inv.call_id}',
        run_id=inv.turn_id,
        call_id=inv.call_id,
        tool_name=inv.tool_name,
        status=_map_tool_status(inv),
        arguments_hash=str(args.get('arguments_hash', '')),
        idempotency_key=inv.idempotency_key,
        result=inv.result_data,
        error=err_str,
        artifact_id=inv.result_artifact_id,
        created_at=_utc(inv.created_at),
        updated_at=_utc(inv.updated_at),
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


def _is_shadowed(seq: int, replacements: list[tuple[int, SurfaceOp]]) -> bool:
    return any(op.start_seq <= seq <= op.end_seq and seq != op_seq for op_seq, op in replacements)
