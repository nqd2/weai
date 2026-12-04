"""Worker lease acquisition, heartbeat renewal, and expired-turn recovery for AgentRepository."""

from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select

from ..models import AgentSession, AgentToolInvocation, AgentTurn, utcnow
from .common import StaleRunError, _utc_datetime


class LeaseRepoMixin:
    """Turn claiming, heartbeats, expired lease recovery, and tool interruption."""

    async def claim_turn_by_id(
        self,
        turn_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 60,
        now: dt.datetime | None = None,
    ) -> AgentTurn:
        if not worker_id:
            raise ValueError('worker_id is required')
        if lease_seconds < 1:
            raise ValueError('lease_seconds must be positive')
        current_time = now or utcnow()
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if turn.status not in {'queued', 'interrupted', 'waiting_approval', 'waiting_user_input', 'paused'}:
                    raise HTTPException(status_code=409, detail='Agent turn cannot be claimed in its current state.')
                unknown = await db.scalar(
                    select(AgentToolInvocation.id)
                    .where(
                        AgentToolInvocation.turn_id == turn.id,
                        AgentToolInvocation.status == 'outcome_unknown',
                    )
                    .limit(1)
                )
                if unknown:
                    raise HTTPException(status_code=409, detail='An unresolved tool outcome blocks turn recovery.')
                turn.status = 'running'
                turn.worker_id = worker_id
                turn.lease_until = current_time + dt.timedelta(seconds=lease_seconds)
                turn.attempts += 1
                turn.started_at = turn.started_at or current_time
                turn.updated_at = current_time
                self._append_event_in_transaction(
                    db, turn, 'turn.started', {'turn_id': turn.id, 'attempt': turn.attempts}
                )
            await db.refresh(turn)
            return turn

    async def claim_turn(
        self,
        worker_id: str,
        *,
        lease_seconds: int = 60,
        now: dt.datetime | None = None,
    ) -> AgentTurn | None:
        if not worker_id:
            raise ValueError('worker_id is required')
        if lease_seconds < 1:
            raise ValueError('lease_seconds must be positive')
        current_time = now or utcnow()
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(
                    select(AgentTurn)
                    .where(AgentTurn.status.in_(('queued', 'interrupted')))
                    .order_by(AgentTurn.created_at, AgentTurn.sequence)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if turn is None:
                    return None
                turn.status = 'running'
                turn.worker_id = worker_id
                turn.lease_until = current_time + dt.timedelta(seconds=lease_seconds)
                turn.attempts += 1
                turn.started_at = turn.started_at or current_time
                turn.updated_at = current_time
                self._append_event_in_transaction(
                    db, turn, 'turn.started', {'turn_id': turn.id, 'attempt': turn.attempts}
                )
            await db.refresh(turn)
            return turn

    async def heartbeat_turn(
        self,
        turn_id: str,
        worker_id: str,
        *,
        run_attempt: int,
        lease_seconds: int = 60,
        now: dt.datetime | None = None,
    ) -> bool:
        if lease_seconds < 1:
            raise ValueError('lease_seconds must be positive')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                current_time = now or utcnow()
                if (
                    turn is None or turn.status != 'running' or turn.worker_id != worker_id
                    or type(run_attempt) is not int or turn.attempts != run_attempt
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= current_time
                ):
                    return False
                turn.lease_until = current_time + dt.timedelta(seconds=lease_seconds)
                turn.updated_at = current_time
                return True

    async def recover_expired_turns(self, *, now: dt.datetime | None = None) -> int:
        current_time = now or utcnow()
        recovered = 0
        async with self._session_factory() as db:
            async with db.begin():
                result = await db.scalars(
                    select(AgentTurn)
                    .where(
                        AgentTurn.status == 'running',
                        AgentTurn.lease_until.is_not(None),
                        AgentTurn.lease_until <= current_time,
                    )
                    .order_by(AgentTurn.created_at)
                    .with_for_update(skip_locked=True)
                )
                for turn in result:
                    invocations = await db.scalars(
                        select(AgentToolInvocation)
                        .where(AgentToolInvocation.turn_id == turn.id, AgentToolInvocation.status == 'running')
                        .with_for_update()
                    )
                    uncertain: list[str] = []
                    retryable: list[str] = []
                    for invocation in invocations:
                        if invocation.retry_safe:
                            invocation.status = 'pending'
                            invocation.started_at = None
                            invocation.updated_at = current_time
                            retryable.append(invocation.call_id)
                        else:
                            invocation.status = 'outcome_unknown'
                            invocation.error = {'code': 'tool_outcome_unknown', 'message': 'Worker lease expired.'}
                            invocation.updated_at = current_time
                            uncertain.append(invocation.call_id)
                    turn.status = 'paused' if uncertain else 'cancelled' if turn.cancel_requested else 'interrupted'
                    turn.worker_id = None
                    turn.lease_until = None
                    turn.updated_at = current_time
                    if turn.status == 'cancelled':
                        turn.completed_at = current_time
                    session = await db.scalar(
                        select(AgentSession).where(AgentSession.id == turn.session_id).with_for_update()
                    )
                    if session is not None:
                        state = dict(session.task_state) if isinstance(session.task_state, dict) else {}
                        active = set(state.get('active_turn_ids') or [])
                        active.discard(turn.id)
                        state['active_turn_ids'] = sorted(active)
                        state['active_turn_id'] = sorted(active)[0] if active else None
                        state['status'] = 'in_progress' if active else turn.status
                        state['updated_at'] = current_time.isoformat()
                        session.task_state = state
                        session.updated_at = current_time
                    self._append_event_in_transaction(
                        db,
                        turn,
                        'turn.recovery_required'
                        if uncertain
                        else 'turn.cancelled'
                        if turn.status == 'cancelled'
                        else 'turn.interrupted',
                        {
                            'turn_id': turn.id,
                            'uncertain_tool_calls': uncertain,
                            'retryable_tool_calls': retryable,
                        },
                    )
                    recovered += 1
        return recovered

    async def interrupt_running_tool_calls(self, turn_id: str, *, run_attempt: int) -> bool:
        """Release retry-safe reads; quarantine interrupted side effects as unknown."""
        current_time = utcnow()
        unknown = False
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    return False
                if (
                    turn.status != 'running' or type(run_attempt) is not int or turn.attempts != run_attempt
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
                ):
                    raise StaleRunError()
                invocations = await db.scalars(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn_id, AgentToolInvocation.status == 'running')
                    .with_for_update()
                )
                for invocation in invocations:
                    if invocation.retry_safe:
                        invocation.status = 'pending'
                        invocation.started_at = None
                        event_type = 'tool.retry_scheduled'
                    else:
                        invocation.status = 'outcome_unknown'
                        invocation.error = {'code': 'tool_outcome_unknown', 'message': 'Execution was interrupted.'}
                        event_type = 'tool.outcome_unknown'
                        unknown = True
                    invocation.updated_at = current_time
                    self._append_event_in_transaction(
                        db,
                        turn,
                        event_type,
                        {'call_id': invocation.call_id, 'tool_name': invocation.tool_name},
                    )
        return unknown
