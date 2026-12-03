"""Session, run, event, checkpoint, and execution lease storage operations."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from harness.seams.types import (
    Checkpoint,
    ConversationEngineBinding,
    EventPage,
    LeaseRecord,
    RunBinding,
    RunState,
    RunStatus,
    SessionRecord,
    SurfaceOp,
    TurnEvent,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ...contracts import validate_checkpoint_binding
from ...models import (
    AgentCheckpoint,
    AgentEvent,
    AgentSession,
    AgentToolInvocation,
    AgentTurn,
    utcnow,
)
from .errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    LeaseConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    SessionNotFoundError,
    StaleFenceError,
    StorageAccessError,
)
from .mappers import (
    _checkpoint_to_harness,
    _collect_contiguous_events,
    _event_to_turn_event,
    _json_safe,
    _map_run_state_to_db,
    _surface_op_to_dict,
    _turn_to_run_binding,
    _turn_to_run_status,
    _utc,
)


class RunsStorageMixin:
    """Session, run, event replay, checkpoint, and lease methods for WeAIPostgresStorageStore."""

    repository: Any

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
        return RunsStorageMixin._session_to_record(existing)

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

    async def list_sessions(
        self,
        owner_id: str,
        *,
        limit: int = 100,
    ) -> tuple[SessionRecord, ...]:
        """List persisted sessions owned by owner_id, most recently updated first."""
        if limit < 1:
            raise ValueError('limit must be >= 1')
        async with self.repository._session_factory() as db:
            rows = await db.scalars(
                select(AgentSession)
                .where(AgentSession.owner_id == owner_id)
                .order_by(AgentSession.updated_at.desc(), AgentSession.created_at.desc())
                .limit(limit)
            )
            return tuple(self._session_to_record(row) for row in rows)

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
