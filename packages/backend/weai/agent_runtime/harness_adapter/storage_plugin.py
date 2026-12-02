"""PostgreSQL/SQLAlchemy StorageService and ArtifactService adapters over AgentRepository."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException
from harness.seams.artifacts import ARTIFACT_SERVICE, ArtifactService, ArtifactTextSlice
from harness.seams.storage import STORAGE_SERVICE, StorageService, SurfaceView
from harness.seams.types import (
    ArtifactRef,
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
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..artifacts import AgentArtifactStore
from ..contracts import validate_checkpoint_binding
from ..models import (
    AgentCheckpoint,
    AgentEvent,
    AgentSession,
    AgentToolInvocation,
    AgentTurn,
    utcnow,
)
from ..repository import AgentRepository

if TYPE_CHECKING:
    from harness.kernel.context import Context


class StorageAccessError(HTTPException, PermissionError):
    """Raised when an owner_id does not match the persisted resource owner."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=403, detail={'code': 'storage_access_denied', 'message': message})
        PermissionError.__init__(self, message)


class SessionNotFoundError(HTTPException, KeyError):
    """Raised when referencing a session_id that does not exist."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=404, detail={'code': 'session_not_found', 'message': message})
        KeyError.__init__(self, message)


class RunNotFoundError(HTTPException, KeyError):
    """Raised when referencing a run_id that does not exist."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=404, detail={'code': 'run_not_found', 'message': message})
        KeyError.__init__(self, message)


class BindingMismatchError(HTTPException, ValueError):
    """Raised when a ConversationEngineBinding or RunBinding conflicts with persisted state."""

    def __init__(self, message: str, *, code: str = 'runtime_binding_mismatch') -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': code, 'message': message})
        ValueError.__init__(self, message)


class IdempotencyConflictError(HTTPException, ValueError):
    """Raised when an idempotency key or unique invocation key is reused with different inputs."""

    def __init__(self, message: str, *, code: str = 'idempotency_key_reused') -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': code, 'message': message})
        ValueError.__init__(self, message)


class QuarantinedInvocationError(HTTPException, RuntimeError):
    """Raised when execution or transition is blocked by an outcome_unknown tool invocation."""

    is_quarantined: bool = True

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'tool_outcome_unknown', 'message': message})
        RuntimeError.__init__(self, message)


class LeaseConflictError(HTTPException, RuntimeError):
    """Raised when attempting to acquire a lease currently held by another active owner."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'lease_conflict', 'message': message})
        RuntimeError.__init__(self, message)


class StaleFenceError(HTTPException, RuntimeError):
    """Raised when a lease heartbeat or status update carries an expired or stale fencing token."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'stale_fencing_token', 'message': message})
        RuntimeError.__init__(self, message)


@dataclass(frozen=True, slots=True)
class PostgresStorageConfig:
    """Configuration for WeAIPostgresStoragePlugin."""

    repository: AgentRepository | None = None
    artifact_store: AgentArtifactStore | None = None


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


class WeAIPostgresStorageStore(StorageService):
    """StorageService backed by WeAI's AgentRepository async PostgreSQL/SQLAlchemy tables."""

    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository
        self._memories: dict[tuple[str, str], MemoryEntry] = {}

    async def create_or_get_session(
        self,
        session_id: str,
        *,
        owner_id: str,
        binding: ConversationEngineBinding,
        metadata: Mapping[str, Any] | None = None,
    ) -> SessionRecord:
        """Create a session or return the existing one, rejecting owner or binding mismatches."""
        meta = dict(metadata or {})
        chat_id = str(meta['chat_id']) if meta.get('chat_id') is not None else None
        parent_session_id = str(meta['parent_session_id']) if meta.get('parent_session_id') else None

        async with self.repository._session_factory() as db:
            existing = await db.get(AgentSession, session_id)
            if existing is None and chat_id is not None:
                existing = await db.scalar(
                    select(AgentSession).where(AgentSession.owner_id == owner_id, AgentSession.chat_id == chat_id)
                )
            if existing is not None:
                return self._validate_existing_session(existing, owner_id=owner_id, binding=binding)

            now = utcnow()
            session = AgentSession(
                id=session_id,
                owner_id=owner_id,
                chat_id=chat_id,
                parent_session_id=parent_session_id,
                engine_type=binding.engine_type,
                engine_version=binding.engine_version,
                status='active',
                next_turn_sequence=1,
                task_state={'session_metadata': _json_safe(meta)} if meta else {},
                created_at=now,
                updated_at=now,
            )
            db.add(session)
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                existing = await db.get(AgentSession, session_id)
                if existing is None and chat_id is not None:
                    existing = await db.scalar(
                        select(AgentSession).where(AgentSession.owner_id == owner_id, AgentSession.chat_id == chat_id)
                    )
                if existing is None:
                    raise
                return self._validate_existing_session(existing, owner_id=owner_id, binding=binding)
            await db.refresh(session)
            return self._session_to_record(session)

    @staticmethod
    def _validate_existing_session(
        existing: AgentSession,
        *,
        owner_id: str,
        binding: ConversationEngineBinding,
    ) -> SessionRecord:
        if existing.owner_id != owner_id:
            raise StorageAccessError(f'Session {existing.id!r} is owned by another principal')
        pinned = ConversationEngineBinding(existing.engine_type, existing.engine_version)
        if pinned != binding:
            raise BindingMismatchError(
                f'Session {existing.id!r} bound to {pinned.engine_type}:{pinned.engine_version}, '
                f'got {binding.engine_type}:{binding.engine_version}',
            )
        return WeAIPostgresStorageStore._session_to_record(existing)

    @staticmethod
    def _session_to_record(session: AgentSession) -> SessionRecord:
        state = session.task_state if isinstance(session.task_state, Mapping) else {}
        meta = dict(state.get('session_metadata') or {})
        return SessionRecord(
            session_id=session.id,
            owner_id=session.owner_id,
            binding=ConversationEngineBinding(session.engine_type, session.engine_version),
            created_at=_utc(session.created_at),
            metadata=meta,
        )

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
        async with self.repository._session_factory() as db:
            async with db.begin():
                existing_idem = await db.scalar(
                    select(AgentTurn).where(
                        AgentTurn.session_id == session_id,
                        AgentTurn.idempotency_key == idempotency_key,
                    )
                )
                if existing_idem is not None:
                    session = await db.get(AgentSession, existing_idem.session_id)
                    if session is None or session.owner_id != owner_id:
                        raise StorageAccessError(f'Run {existing_idem.id!r} is owned by another principal')
                    return self._validate_idempotent_turn(
                        existing_idem, session, session_id=session_id, binding=binding, request_hash=request_hash
                    )

                existing_id = await db.get(AgentTurn, run_id)
                if existing_id is not None:
                    raise IdempotencyConflictError(f'Run {run_id!r} already exists with a different idempotency_key')

                session = await db.scalar(select(AgentSession).where(AgentSession.id == session_id).with_for_update())
                if session is None:
                    raise SessionNotFoundError(f'Session {session_id!r} not found')
                if session.owner_id != owner_id:
                    raise StorageAccessError(f'Session {session_id!r} is owned by another principal')
                pinned = ConversationEngineBinding(session.engine_type, session.engine_version)
                if not binding.matches_conversation(pinned):
                    raise BindingMismatchError(
                        f'RunBinding {binding.engine_type}:{binding.engine_version} mismatches '
                        f'session binding {pinned.engine_type}:{pinned.engine_version}',
                    )

                seq = session.next_turn_sequence
                session.next_turn_sequence += 1
                now = utcnow()
                session.updated_at = now
                turn = AgentTurn(
                    id=run_id,
                    session_id=session_id,
                    sequence=seq,
                    status='queued',
                    request_payload={'request_hash': request_hash, 'harness': True},
                    idempotency_key=idempotency_key,
                    engine_type=binding.engine_type,
                    engine_version=binding.engine_version,
                    engine_run_id=binding.engine_run_id or run_id,
                    engine_thread_id=binding.engine_thread_id or session_id,
                    tool_contract_version=binding.tool_contract_version,
                    skill_snapshot_version=binding.skill_snapshot_version,
                    attempts=0,
                    next_event_sequence=1,
                    checkpoint_version=0,
                    created_at=now,
                    updated_at=now,
                )
                db.add(turn)
            await db.refresh(turn)
            return _turn_to_run_status(turn, session)

    @staticmethod
    def _validate_idempotent_turn(
        turn: AgentTurn,
        session: AgentSession,
        *,
        session_id: str,
        binding: RunBinding,
        request_hash: str,
    ) -> RunStatus:
        payload = turn.request_payload if isinstance(turn.request_payload, dict) else {}
        stored_hash = payload.get('request_hash')
        if turn.session_id != session_id or stored_hash != request_hash or _turn_to_run_binding(turn) != binding:
            raise IdempotencyConflictError('Idempotency key was reused with different run parameters')
        return _turn_to_run_status(turn, session)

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
        serialized_op = _surface_op_to_dict(surface_op)
        body = _json_safe(dict(payload or {}))
        if serialized_op is not None:
            body['__surface_op__'] = serialized_op

        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {run_id!r} not found')
                if turn.session_id != session_id:
                    raise BindingMismatchError(f'Run {run_id!r} belongs to session {turn.session_id!r}')
                if event_id is not None:
                    dup = await db.get(AgentEvent, event_id)
                    if dup is not None:
                        if dup.turn_id != run_id:
                            raise IdempotencyConflictError(f'Event id {event_id!r} belongs to another run')
                        return _event_to_turn_event(dup)

                seq = turn.next_event_sequence
                turn.next_event_sequence += 1
                now = utcnow()
                turn.updated_at = now
                event = AgentEvent(
                    id=event_id or str(uuid.uuid4()),
                    session_id=session_id,
                    turn_id=run_id,
                    sequence=seq,
                    event_type=kind[:96],
                    payload=body,
                    created_at=now,
                )
                db.add(event)
            await db.refresh(event)
            return _event_to_turn_event(event)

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

        async with self.repository._session_factory() as db:
            turn = await db.get(AgentTurn, run_id)
            if turn is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')
            session = await db.get(AgentSession, turn.session_id)
            if session is None:
                raise SessionNotFoundError(f'Session {turn.session_id!r} not found')
            if owner_id is not None and session.owner_id != owner_id:
                raise StorageAccessError(f'Run {run_id!r} is owned by another principal')

            rows = await db.scalars(
                select(AgentEvent)
                .where(AgentEvent.turn_id == run_id, AgentEvent.sequence > after_sequence)
                .order_by(AgentEvent.sequence.asc())
                .limit(limit)
            )
            events = [_event_to_turn_event(row) for row in rows]
            latest_seq = max(0, turn.next_event_sequence - 1)
            contiguous, gap_detected = _collect_contiguous_events(
                events, after_sequence=after_sequence, latest_sequence=latest_seq, limit=limit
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

            cp = await db.scalar(
                select(AgentCheckpoint)
                .where(AgentCheckpoint.turn_id == run_id)
                .order_by(AgentCheckpoint.version.desc())
                .limit(1)
            )
            has_unknown = await self._has_unknown_in_db(db, run_id)
            snapshot: Checkpoint | RunStatus = (
                _checkpoint_to_harness(cp, turn)
                if cp is not None
                else _turn_to_run_status(turn, session, has_unknown=has_unknown)
            )
            return EventPage(
                events=contiguous,
                snapshot_required=True,
                gap_detected=True,
                snapshot=snapshot,
                next_after_sequence=next_after,
            )

    async def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Persist a versioned checkpoint bound to a specific RunBinding."""
        cp_data = {
            'schema_version': 1,
            'sequence': checkpoint.sequence,
            'binding': asdict(checkpoint.binding),
            'state': _json_safe(dict(checkpoint.state)),
        }
        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == checkpoint.run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {checkpoint.run_id!r} not found')
                if turn.session_id != checkpoint.session_id:
                    raise BindingMismatchError(f'Checkpoint session {checkpoint.session_id!r} mismatches run session')
                if checkpoint.binding != _turn_to_run_binding(turn):
                    raise BindingMismatchError('Checkpoint RunBinding mismatches persisted RunBinding')

                existing = await db.scalar(
                    select(AgentCheckpoint).where(
                        AgentCheckpoint.turn_id == checkpoint.run_id,
                        AgentCheckpoint.version == checkpoint.version,
                    )
                )
                if existing is not None:
                    parsed = _checkpoint_to_harness(existing, turn)
                    if parsed.sequence == checkpoint.sequence and dict(parsed.state) == dict(cp_data['state']):
                        return parsed
                    raise IdempotencyConflictError(
                        f'Checkpoint {checkpoint.run_id!r} v{checkpoint.version} already exists with different content'
                    )

                now = utcnow()
                turn.checkpoint_version = max(turn.checkpoint_version, checkpoint.version)
                turn.updated_at = now
                db.add(
                    AgentCheckpoint(
                        id=str(uuid.uuid4()),
                        session_id=checkpoint.session_id,
                        turn_id=checkpoint.run_id,
                        version=checkpoint.version,
                        kind='harness',
                        data=cp_data,
                        created_at=_utc(checkpoint.created_at),
                    )
                )
        return checkpoint

    async def load_checkpoint(
        self,
        run_id: str,
        *,
        expected_binding: RunBinding | None = None,
    ) -> Checkpoint | None:
        """Load the latest checkpoint for run_id, rejecting mismatched bindings."""
        async with self.repository._session_factory() as db:
            turn = await db.get(AgentTurn, run_id)
            if turn is None:
                return None
            if expected_binding is not None:
                validate_checkpoint_binding(_turn_to_run_binding(turn), expected_binding)
                if _turn_to_run_binding(turn) != expected_binding:
                    raise BindingMismatchError('RunBinding mismatch while loading checkpoint')
            row = await db.scalar(
                select(AgentCheckpoint)
                .where(AgentCheckpoint.turn_id == run_id)
                .order_by(AgentCheckpoint.version.desc())
                .limit(1)
            )
            if row is None:
                return None
            cp = _checkpoint_to_harness(row, turn)
            if expected_binding is not None:
                validate_checkpoint_binding(cp, expected_binding)
                if cp.binding != expected_binding:
                    raise BindingMismatchError('Checkpoint RunBinding does not match expected binding')
            return cp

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
        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {run_id!r} not found')
                existing = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == run_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if existing is not None:
                    record = _invocation_to_record(existing)
                    if record.tool_name != tool_name or record.arguments_hash != arguments_hash:
                        raise IdempotencyConflictError(
                            f'Tool invocation {run_id}:{call_id} already exists with different tool/arguments'
                        )
                    return record

                if await self._has_unknown_in_db(db, run_id):
                    raise QuarantinedInvocationError(f'Run {run_id!r} has a quarantined outcome_unknown invocation')

                now = utcnow()
                inv = AgentToolInvocation(
                    id=str(uuid.uuid4()),
                    session_id=turn.session_id,
                    turn_id=run_id,
                    call_id=call_id,
                    tool_name=tool_name,
                    arguments={'arguments_hash': arguments_hash},
                    status='running',
                    retry_safe=False,
                    idempotency_key=idempotency_key or f'{run_id}:{call_id}',
                    attempt_count=1,
                    started_at=now,
                    created_at=now,
                    updated_at=now,
                )
                db.add(inv)
            await db.refresh(inv)
            return _invocation_to_record(inv)

    async def complete_tool_invocation(
        self,
        invocation_key: str,
        *,
        result: Any = None,
        artifact_id: str | None = None,
    ) -> ToolInvocationRecord:
        """Mark a claimed tool invocation as completed."""
        run_id, call_id = _split_invocation_key(invocation_key)
        async with self.repository._session_factory() as db:
            async with db.begin():
                inv = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == run_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise KeyError(f'Tool invocation {invocation_key!r} not found')
                if inv.status == 'outcome_unknown':
                    raise QuarantinedInvocationError(
                        f'Tool invocation {invocation_key!r} is quarantined and requires explicit reconciliation'
                    )
                if inv.status != 'running':
                    raise IdempotencyConflictError(
                        f'Tool invocation {invocation_key!r} cannot complete from status {inv.status!r}'
                    )
                now = utcnow()
                inv.status = 'succeeded'
                inv.result_data = _json_safe(result) if result is not None else None
                inv.result_artifact_id = artifact_id
                inv.error = None
                inv.completed_at = now
                inv.updated_at = now
            await db.refresh(inv)
            return _invocation_to_record(inv)

    async def fail_tool_invocation(
        self,
        invocation_key: str,
        *,
        error: str,
        uncertain: bool = False,
    ) -> ToolInvocationRecord:
        """Mark a tool invocation as failed, or quarantine as outcome_unknown when uncertain."""
        run_id, call_id = _split_invocation_key(invocation_key)
        async with self.repository._session_factory() as db:
            async with db.begin():
                inv = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == run_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise KeyError(f'Tool invocation {invocation_key!r} not found')
                if inv.status == 'outcome_unknown':
                    raise QuarantinedInvocationError(f'Tool invocation {invocation_key!r} is already quarantined')
                if inv.status != 'running':
                    raise IdempotencyConflictError(
                        f'Tool invocation {invocation_key!r} cannot fail from status {inv.status!r}'
                    )
                now = utcnow()
                inv.status = 'outcome_unknown' if uncertain else 'failed'
                inv.error = {'code': 'tool_outcome_unknown' if uncertain else 'tool_failed', 'message': error}
                inv.completed_at = now
                inv.updated_at = now
                if uncertain:
                    turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                    if turn is not None:
                        turn.status = 'paused'
                        turn.worker_id = None
                        turn.lease_until = None
                        turn.error = {'code': 'quarantined', 'harness_status': 'quarantined', 'message': error}
                        turn.updated_at = now
            await db.refresh(inv)
            return _invocation_to_record(inv)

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
        run_id, call_id = _split_invocation_key(invocation_key)
        async with self.repository._session_factory() as db:
            async with db.begin():
                inv = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == run_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise KeyError(f'Tool invocation {invocation_key!r} not found')
                if inv.status != 'outcome_unknown':
                    raise IdempotencyConflictError(
                        f'Tool invocation {invocation_key!r} is {inv.status!r}, not outcome_unknown'
                    )
                now = utcnow()
                inv.status = 'succeeded' if resolution == 'completed' else 'failed'
                inv.result_data = _json_safe(result) if result is not None else None
                inv.error = {'code': 'reconciled', 'message': error} if error else None
                inv.approval_status = 'reconciled'
                inv.approved_by = reconciled_by
                inv.updated_at = now
                inv.completed_at = now
                await db.flush()
                if not await self._has_unknown_in_db(db, run_id):
                    turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                    if turn is not None and turn.status == 'paused':
                        turn.status = 'interrupted'
                        turn.error = None
                        turn.updated_at = now
            await db.refresh(inv)
            return _invocation_to_record(inv)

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
        async with self.repository._session_factory() as db:
            turn = await db.get(AgentTurn, run_id)
            if turn is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')
            rows = await db.scalars(
                select(AgentEvent).where(AgentEvent.turn_id == run_id).order_by(AgentEvent.sequence.asc())
            )
            all_events = [_event_to_turn_event(r) for r in rows]
        replacements = [
            (ev.sequence, ev.surface_op)
            for ev in all_events
            if ev.surface_op is not None and ev.surface_op.op == 'replace'
        ]
        visible: list[TurnEvent] = []
        for ev in all_events:
            if ev.sequence <= after_sequence or _is_shadowed(ev.sequence, replacements):
                continue
            visible.append(ev)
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
        """Acquire or take over an expired run execution lease with a monotonic fencing token."""
        if not owner_token:
            raise ValueError('owner_token is required')
        if ttl_seconds < 0:
            raise ValueError('ttl_seconds must be >= 0')
        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {run_id!r} not found')
                now = utcnow()
                if (
                    turn.lease_until is not None
                    and _utc(turn.lease_until) > now
                    and turn.worker_id
                    and turn.worker_id != owner_token
                ):
                    raise LeaseConflictError(
                        f'Run {run_id!r} lease is active under another owner until {_utc(turn.lease_until).isoformat()}'
                    )
                expires_at = now + dt.timedelta(seconds=ttl_seconds)
                turn.attempts += 1
                turn.worker_id = owner_token
                turn.lease_until = expires_at
                turn.started_at = turn.started_at or now
                turn.updated_at = now
                fencing = turn.attempts
        return LeaseRecord(run_id=run_id, owner_token=owner_token, fencing_token=fencing, expires_at=expires_at)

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
        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {run_id!r} not found')
                now = utcnow()
                if (
                    turn.worker_id != owner_token
                    or turn.attempts != fencing_token
                    or turn.lease_until is None
                    or _utc(turn.lease_until) <= now
                ):
                    raise StaleFenceError(
                        f'Lease heartbeat rejected for run {run_id!r}: stale token or expired lease'
                    )
                expires_at = now + dt.timedelta(seconds=ttl_seconds)
                turn.lease_until = expires_at
                turn.updated_at = now
        return LeaseRecord(run_id=run_id, owner_token=owner_token, fencing_token=fencing_token, expires_at=expires_at)

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""
        self._memories[(entry.owner_id, entry.memory_id)] = entry
        return entry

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
        matches: list[MemoryEntry] = []
        q = query.lower().strip() if query else ''
        req_tags = set(tags)
        for (item_owner, _), entry in self._memories.items():
            if item_owner != owner_id:
                continue
            if namespace is not None and entry.namespace != namespace:
                continue
            if req_tags and not req_tags.issubset(set(entry.tags)):
                continue
            if q and q not in entry.key.lower() and q not in entry.content.lower():
                continue
            matches.append(entry)
            if len(matches) >= limit:
                break
        return tuple(matches)

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by owner_id."""
        return self._memories.pop((owner_id, memory_id), None) is not None

    async def get_run_status(self, run_id: str, *, owner_id: str | None = None) -> RunStatus | None:
        """Return owner-scoped run status, binding, checkpoint version, and latest sequence."""
        async with self.repository._session_factory() as db:
            turn = await db.get(AgentTurn, run_id)
            if turn is None:
                return None
            session = await db.get(AgentSession, turn.session_id)
            if session is None:
                return None
            if owner_id is not None and session.owner_id != owner_id:
                raise StorageAccessError(f'Run {run_id!r} is owned by another principal')
            has_unknown = await self._has_unknown_in_db(db, run_id)
            return _turn_to_run_status(turn, session, has_unknown=has_unknown)

    async def update_run_status(
        self,
        run_id: str,
        *,
        status: RunState,
        cancel_requested: bool | None = None,
        error: str | None = None,
        fencing_token: int | None = None,
    ) -> RunStatus:
        """Update run status, enforcing fencing token and quarantine checks."""
        async with self.repository._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == run_id).with_for_update())
                if turn is None:
                    raise RunNotFoundError(f'Run {run_id!r} not found')
                session = await db.get(AgentSession, turn.session_id)
                if session is None:
                    raise SessionNotFoundError(f'Session {turn.session_id!r} not found')
                if fencing_token is not None and turn.attempts != fencing_token:
                    raise StaleFenceError(
                        f'Stale fencing_token={fencing_token} (current={turn.attempts}) for run {run_id!r}'
                    )
                has_unknown = await self._has_unknown_in_db(db, run_id)
                if has_unknown and status not in ('quarantined',):
                    raise QuarantinedInvocationError(
                        f'Run {run_id!r} cannot transition to {status!r} with unresolved outcome_unknown invocations'
                    )
                db_status, db_error = _map_run_state_to_db(status, error)
                now = utcnow()
                turn.status = db_status
                if cancel_requested is not None:
                    turn.cancel_requested = bool(cancel_requested)
                if error is not None or status in ('quarantined', 'completed', 'running'):
                    turn.error = db_error
                if status in ('completed', 'failed', 'cancelled'):
                    turn.completed_at = now
                release_states = (
                    'completed',
                    'failed',
                    'cancelled',
                    'waiting_approval',
                    'waiting_user_input',
                    'quarantined',
                )
                if status in release_states:
                    turn.worker_id = None
                    turn.lease_until = None
                turn.updated_at = now
            await db.refresh(turn)
            return _turn_to_run_status(turn, session, has_unknown=has_unknown)

    @staticmethod
    async def _has_unknown_in_db(db: Any, run_id: str) -> bool:
        found = await db.scalar(
            select(AgentToolInvocation.id)
            .where(AgentToolInvocation.turn_id == run_id, AgentToolInvocation.status == 'outcome_unknown')
            .limit(1)
        )
        return found is not None


def _split_invocation_key(invocation_key: str) -> tuple[str, str]:
    if ':' not in invocation_key:
        raise ValueError(f'Invalid invocation_key: {invocation_key!r}')
    run_id, call_id = invocation_key.split(':', 1)
    return run_id, call_id


class WeAIArtifactStoreAdapter(ArtifactService):
    """ArtifactService adapter over WeAI's AgentArtifactStore."""

    def __init__(self, store: AgentArtifactStore) -> None:
        self._store = store

    async def put_bytes(
        self,
        data: bytes,
        *,
        owner_id: str,
        content_type: str = 'application/octet-stream',
    ) -> ArtifactRef:
        art = await self._store.put(owner_id, 'artifact', data, content_type)
        return ArtifactRef(
            artifact_id=art.id,
            sha256=art.sha256,
            size_bytes=art.size_bytes,
            owner_id=art.owner_id,
            content_type=art.mime_type,
            created_at=_utc(art.created_at),
        )

    async def put_text(
        self,
        text: str,
        *,
        owner_id: str,
        content_type: str = 'text/plain; charset=utf-8',
    ) -> ArtifactRef:
        return await self.put_bytes(text.encode('utf-8'), owner_id=owner_id, content_type=content_type)

    async def get_ref(self, artifact_id: str, *, owner_id: str) -> ArtifactRef | None:
        art = await self._store.repository.get_artifact(artifact_id, owner_id=owner_id)
        if art is None:
            return None
        return ArtifactRef(
            artifact_id=art.id,
            sha256=art.sha256,
            size_bytes=art.size_bytes,
            owner_id=art.owner_id,
            content_type=art.mime_type,
            created_at=_utc(art.created_at),
        )

    async def read_bytes(self, artifact_id: str, *, owner_id: str) -> bytes:
        data = await self._store.read(owner_id, artifact_id)
        art = await self._store.repository.get_artifact(artifact_id, owner_id=owner_id)
        if art is not None and hashlib.sha256(data).hexdigest() != art.sha256:
            raise HTTPException(status_code=500, detail={'code': 'artifact_checksum_mismatch'})
        return data

    async def read_text_range(
        self,
        artifact_id: str,
        offset: int = 0,
        limit: int = 24_000,
        owner_id: str = '',
    ) -> ArtifactTextSlice:
        text, start, end, total_bytes = await self._store.read_text_range(
            owner_id, artifact_id, offset=offset, length=limit
        )
        return ArtifactTextSlice(
            artifact_id=artifact_id,
            text=text,
            offset=start,
            next_offset=end,
            total_bytes=total_bytes,
            has_more=end < total_bytes,
        )


def _resolve_config(config: Any) -> PostgresStorageConfig:
    if config is None:
        return PostgresStorageConfig()
    if isinstance(config, PostgresStorageConfig):
        return config
    if isinstance(config, Mapping):
        return PostgresStorageConfig(
            repository=config.get('repository'),
            artifact_store=config.get('artifact_store'),
        )
    raise TypeError(f'Unsupported WeAIPostgresStoragePlugin config: {type(config).__name__}')


class WeAIPostgresStoragePlugin:
    """Plugin providing STORAGE_SERVICE (and optional ARTIFACT_SERVICE) backed by AgentRepository."""

    name: str = 'weai-postgres-storage'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(
        self,
        repository: AgentRepository | None = None,
        *,
        artifact_store: AgentArtifactStore | None = None,
    ) -> None:
        self._repository = repository
        self._artifact_store = artifact_store

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAIPostgresStorageStore under STORAGE_SERVICE on ``ctx``."""
        resolved = _resolve_config(config)
        repo = resolved.repository or self._repository
        if repo is None:
            from weai.internal.db import AsyncSessionLocal

            repo = AgentRepository(AsyncSessionLocal)
        store = WeAIPostgresStorageStore(repo)
        ctx.provide(STORAGE_SERVICE, store)
        art_store = resolved.artifact_store or self._artifact_store
        if art_store is not None:
            ctx.provide(ARTIFACT_SERVICE, WeAIArtifactStoreAdapter(art_store))


assert isinstance(WeAIPostgresStorageStore(AgentRepository(None)), StorageService)  # type: ignore[arg-type]
assert isinstance(WeAIArtifactStoreAdapter(None), ArtifactService)  # type: ignore[arg-type]
