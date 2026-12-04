"""Turn lifecycle, binding, status, and cancellation operations for AgentRepository."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from ..contracts import RunBinding
from ..models import (
    AgentCheckpoint,
    AgentEvent,
    AgentSession,
    AgentToolInvocation,
    AgentTurn,
    utcnow,
)
from .common import StaleRunError, _require_current_run, _same_json_value, _utc_datetime


class TurnRepoMixin:
    """Turn creation, lookup, status transitions, cancellation, and completion."""

    async def create_turn(
        self,
        session_id: str,
        request_payload: dict,
        *,
        model_id: str | None = None,
        chat_message_id: str | None = None,
        user_message_id: str | None = None,
        idempotency_key: str | None = None,
        tool_contract_version: str = 'pending',
        skill_snapshot_version: str = 'pending',
        continuation: bool = False,
    ) -> AgentTurn:
        if not isinstance(request_payload, dict):
            raise ValueError('request_payload must be an object')
        if idempotency_key is not None and (not idempotency_key or len(idempotency_key) > 255):
            raise ValueError('idempotency_key must contain 1 to 255 characters')
        async with self._session_factory() as db:
            async with db.begin():
                session = await db.scalar(select(AgentSession).where(AgentSession.id == session_id).with_for_update())
                if session is None:
                    raise HTTPException(status_code=404, detail='Agent session not found.')
                if idempotency_key is not None:
                    existing = await db.scalar(
                        select(AgentTurn).where(
                            AgentTurn.session_id == session_id,
                            AgentTurn.idempotency_key == idempotency_key,
                        )
                    )
                    if existing is not None:
                        same_request = (
                            _same_json_value(existing.request_payload, request_payload)
                            and existing.model_id == model_id
                            and existing.chat_message_id == chat_message_id
                            and existing.user_message_id == user_message_id
                            and existing.engine_type == session.engine_type
                            and existing.engine_version == session.engine_version
                            and (tool_contract_version == 'pending'
                                 or existing.tool_contract_version == tool_contract_version)
                            and (skill_snapshot_version == 'pending'
                                 or existing.skill_snapshot_version == skill_snapshot_version)
                        )
                        if not same_request:
                            raise HTTPException(
                                status_code=409,
                                detail={
                                    'code': 'idempotency_key_reused',
                                    'message': 'The idempotency key was already used for a different run request.',
                                },
                            )
                        turn = existing
                        duplicate = True
                    else:
                        duplicate = False
                else:
                    duplicate = False
                    turn = None
                if duplicate:
                    pass
                else:
                    if continuation:
                        previous = await db.scalar(
                            select(AgentTurn).where(
                                AgentTurn.session_id == session_id,
                                AgentTurn.chat_message_id == chat_message_id,
                            ).order_by(AgentTurn.sequence.desc()).limit(1)
                        )
                        if previous is None or previous.status not in {'completed', 'failed', 'cancelled'}:
                            raise HTTPException(status_code=409, detail={
                                'code': 'continuation_not_allowed',
                                'message': 'Only a terminal response can be continued. Resume or reconcile the existing run first.',
                            })
                    sequence = session.next_turn_sequence
                    session.next_turn_sequence += 1
                    session.updated_at = utcnow()
                    turn_id = str(uuid4())
                    turn = AgentTurn(
                        id=turn_id,
                        session_id=session_id,
                        sequence=sequence,
                        status='queued',
                        request_payload=request_payload,
                        idempotency_key=idempotency_key,
                        engine_type=session.engine_type,
                        engine_version=session.engine_version,
                        engine_run_id=turn_id,
                        engine_thread_id=session.id,
                        tool_contract_version=tool_contract_version,
                        skill_snapshot_version=skill_snapshot_version,
                        model_id=model_id,
                        chat_message_id=chat_message_id,
                        user_message_id=user_message_id,
                        attempts=0,
                        next_event_sequence=2,
                        checkpoint_version=0,
                        created_at=utcnow(),
                        updated_at=utcnow(),
                    )
                    db.add(turn)
                    # The event has a foreign key to the new turn. Persist the
                    # parent row before adding dependent rows; SQLAlchemy does
                    # not infer this ordering without an ORM relationship.
                    await db.flush()
                    db.add(
                        AgentEvent(
                            id=str(uuid4()),
                            session_id=session_id,
                            turn_id=turn.id,
                            sequence=1,
                            event_type='turn.queued',
                            payload={'turn_id': turn.id, 'sequence': sequence},
                            created_at=utcnow(),
                        )
                    )
            if not duplicate:
                await db.refresh(turn)
            return turn

    async def find_resumable_turn(self, session_id: str, chat_message_id: str) -> AgentTurn | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentTurn)
                .where(
                    AgentTurn.session_id == session_id,
                    AgentTurn.chat_message_id == chat_message_id,
                    AgentTurn.status.in_(('waiting_approval', 'waiting_user_input', 'interrupted', 'paused')),
                )
                .order_by(AgentTurn.sequence.desc())
                .limit(1)
            )

    async def set_turn_status(
        self,
        turn_id: str,
        status: str,
        *,
        run_attempt: int,
        event_type: str,
        payload: dict | None = None,
        error: dict | None = None,
    ) -> AgentTurn:
        if status not in {'waiting_approval', 'waiting_user_input', 'paused', 'failed', 'interrupted', 'cancelled'}:
            raise ValueError(f'unsupported turn state: {status}')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if turn.status in {'completed', 'failed', 'cancelled'}:
                    raise HTTPException(status_code=409, detail='Terminal turn state cannot be changed.')
                if (
                    turn.status != 'running' or type(run_attempt) is not int or turn.attempts != run_attempt
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
                ):
                    raise StaleRunError()
                turn.status = status
                turn.worker_id = None
                turn.lease_until = None
                turn.error = error
                turn.updated_at = utcnow()
                if status in {'failed', 'cancelled'}:
                    turn.completed_at = turn.updated_at
                self._append_event_in_transaction(db, turn, event_type, payload or {'turn_id': turn_id})
            await db.refresh(turn)
            return turn

    async def get_owned_turn(self, turn_id: str, *, owner_id: str) -> AgentTurn | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentTurn)
                .join(AgentSession, AgentTurn.session_id == AgentSession.id)
                .where(AgentTurn.id == turn_id, AgentSession.owner_id == owner_id)
            )

    async def request_cancel_turn(self, turn_id: str, *, owner_id: str) -> AgentTurn:
        """Persist cancellation once; active handlers observe the durable request."""
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(
                    select(AgentTurn)
                    .join(AgentSession, AgentTurn.session_id == AgentSession.id)
                    .where(AgentTurn.id == turn_id, AgentSession.owner_id == owner_id)
                    .with_for_update()
                )
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if turn.status in {'completed', 'failed', 'cancelled'} or turn.cancel_requested:
                    return turn
                if turn.status == 'running':
                    turn.cancel_requested = True
                    turn.updated_at = utcnow()
                    self._append_event_in_transaction(
                        db, turn, 'turn.cancel_requested', {'turn_id': turn.id}
                    )
                else:
                    unknown = await db.scalar(
                        select(AgentToolInvocation.id)
                        .where(
                            AgentToolInvocation.turn_id == turn.id,
                            AgentToolInvocation.status == 'outcome_unknown',
                        )
                        .limit(1)
                    )
                    if unknown:
                        turn.cancel_requested = True
                        turn.updated_at = utcnow()
                        self._append_event_in_transaction(
                            db, turn, 'turn.cancel_requested', {'turn_id': turn.id, 'recovery_required': True}
                        )
                    else:
                        turn.status = 'cancelled'
                        turn.completed_at = utcnow()
                        turn.updated_at = turn.completed_at
                        turn.worker_id = None
                        turn.lease_until = None
                        self._append_event_in_transaction(db, turn, 'turn.cancelled', {'turn_id': turn.id})
            await db.refresh(turn)
            return turn

    async def is_cancel_requested(self, turn_id: str) -> bool:
        async with self._session_factory() as db:
            turn = await db.get(AgentTurn, turn_id)
            return bool(turn and turn.cancel_requested)

    async def get_turn_status(self, turn_id: str, *, owner_id: str) -> dict[str, Any] | None:
        """Return an owner-scoped recovery snapshot without request or tool secrets."""
        async with self._session_factory() as db:
            row = await db.execute(
                select(AgentTurn, AgentSession)
                .join(AgentSession, AgentTurn.session_id == AgentSession.id)
                .where(AgentTurn.id == turn_id, AgentSession.owner_id == owner_id)
            )
            result = row.one_or_none()
            if result is None:
                return None
            turn, session = result
            latest_sequence = max(0, turn.next_event_sequence - 1)
            checkpoint = await db.scalar(
                select(AgentCheckpoint)
                .where(AgentCheckpoint.turn_id == turn.id)
                .order_by(AgentCheckpoint.version.desc())
                .limit(1)
            )
            return {
                'turn_id': turn.id,
                'session_id': session.id,
                'chat_id': session.chat_id,
                'status': turn.status,
                'cancel_requested': turn.cancel_requested,
                'latest_sequence': latest_sequence,
                'checkpoint_version': checkpoint.version if checkpoint else 0,
                'conversation_binding': {
                    'engine_type': session.engine_type,
                    'engine_version': session.engine_version,
                },
                'run_binding': {
                    'engine_type': turn.engine_type,
                    'engine_version': turn.engine_version,
                    'engine_run_id': turn.engine_run_id,
                    'engine_thread_id': turn.engine_thread_id,
                    'tool_contract_version': turn.tool_contract_version,
                    'skill_snapshot_version': turn.skill_snapshot_version,
                },
            }

    async def get_run_binding(self, turn_id: str) -> RunBinding:
        async with self._session_factory() as db:
            turn = await db.get(AgentTurn, turn_id)
            if turn is None:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            session = await db.get(AgentSession, turn.session_id)
            if session is None:
                raise HTTPException(status_code=404, detail='Agent session not found.')
            return RunBinding.from_records(session, turn)

    async def bind_run_contract(
        self, turn_id: str, *, tool_contract_version: str, skill_snapshot_version: str,
        run_attempt: int | None = None,
    ) -> RunBinding:
        if not tool_contract_version or not skill_snapshot_version:
            raise ValueError('tool and skill snapshot versions are required')
        if len(tool_contract_version) > 255 or len(skill_snapshot_version) > 255:
            raise ValueError('runtime contract versions must not exceed 255 characters')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if run_attempt is not None:
                    _require_current_run(turn, run_attempt)
                session = await db.get(AgentSession, turn.session_id)
                if session is None:
                    raise HTTPException(status_code=404, detail='Agent session not found.')
                RunBinding.from_records(session, turn)
                current_pair = (turn.tool_contract_version, turn.skill_snapshot_version)
                requested_pair = (tool_contract_version, skill_snapshot_version)
                if current_pair == ('pending', 'pending'):
                    turn.tool_contract_version, turn.skill_snapshot_version = requested_pair
                    turn.updated_at = utcnow()
                    self._append_event_in_transaction(
                        db,
                        turn,
                        'run.binding_finalized',
                        {
                            'tool_contract_version': tool_contract_version,
                            'skill_snapshot_version': skill_snapshot_version,
                        },
                    )
                elif current_pair != requested_pair:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            'code': 'runtime_snapshot_mismatch',
                            'message': 'A run cannot change its tool contract or skill snapshot while resuming.',
                        },
                    )
                return RunBinding.from_records(session, turn)

    async def get_turn(self, turn_id: str) -> AgentTurn | None:
        async with self._session_factory() as db:
            return await db.get(AgentTurn, turn_id)

    async def complete_turn(self, turn_id: str, *, run_attempt: int, result: dict | None = None) -> AgentTurn:
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if (
                    turn.status != 'running' or type(run_attempt) is not int or turn.attempts != run_attempt
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
                ):
                    raise StaleRunError()
                unresolved = await db.scalar(
                    select(AgentToolInvocation.id)
                    .where(
                        AgentToolInvocation.turn_id == turn.id,
                        AgentToolInvocation.status.in_(('pending', 'running', 'waiting_approval', 'outcome_unknown')),
                    )
                    .limit(1)
                )
                if unresolved:
                    raise HTTPException(status_code=409, detail='Agent turn has unresolved tool calls.')
                turn.status = 'completed'
                turn.worker_id = None
                turn.lease_until = None
                turn.completed_at = utcnow()
                turn.updated_at = turn.completed_at
                if turn.cancel_requested:
                    turn.status = 'cancelled'
                    self._append_event_in_transaction(db, turn, 'turn.cancelled', {'turn_id': turn.id})
                else:
                    self._append_event_in_transaction(db, turn, 'turn.completed', {'turn_id': turn.id, **(result or {})})
            await db.refresh(turn)
            return turn
