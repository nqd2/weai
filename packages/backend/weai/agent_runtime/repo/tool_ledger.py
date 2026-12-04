"""Tool invocation ledger and approval persistence for AgentRepository."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from ..models import AgentSession, AgentToolInvocation, AgentTurn, utcnow
from .common import StaleRunError, _same_json_value, _utc_datetime


class ToolLedgerRepoMixin:
    """Durable tool invocation tracking, approvals, completions, and failure quarantine."""

    async def has_unresolved_tool_calls(self, turn_id: str) -> bool:
        async with self._session_factory() as db:
            result = await db.scalar(
                select(AgentToolInvocation.id)
                .where(
                    AgentToolInvocation.turn_id == turn_id,
                    AgentToolInvocation.status.in_(('pending', 'running', 'waiting_approval', 'outcome_unknown')),
                )
                .limit(1)
            )
            return result is not None

    async def has_unknown_tool_outcomes(self, turn_id: str) -> bool:
        async with self._session_factory() as db:
            result = await db.scalar(
                select(AgentToolInvocation.id)
                .where(
                    AgentToolInvocation.turn_id == turn_id,
                    AgentToolInvocation.status == 'outcome_unknown',
                )
                .limit(1)
            )
            return result is not None

    async def begin_tool_call(
        self,
        turn_id: str,
        *,
        call_id: str,
        tool_name: str,
        arguments: dict,
        retry_safe: bool,
        run_attempt: int,
        idempotency_key: str | None = None,
    ) -> tuple[AgentToolInvocation, bool]:
        if not call_id or not tool_name:
            raise ValueError('call_id and tool_name are required')
        if not isinstance(arguments, dict):
            raise ValueError('tool arguments must be an object')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if turn.status != 'running':
                    raise HTTPException(status_code=409, detail='Agent turn is not running.')
                if type(run_attempt) is not int or turn.attempts != run_attempt:
                    raise HTTPException(status_code=409, detail='Agent run attempt is stale.')
                if turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow():
                    raise HTTPException(status_code=409, detail='Agent run lease has expired.')
                if turn.cancel_requested:
                    raise HTTPException(status_code=409, detail='Agent turn cancellation has been requested.')
                invocation = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn.id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                current_time = utcnow()
                acquired = False
                if invocation is None:
                    invocation = AgentToolInvocation(
                        id=str(uuid4()),
                        session_id=turn.session_id,
                        turn_id=turn.id,
                        call_id=call_id,
                        tool_name=tool_name,
                        arguments=arguments,
                        status='running',
                        retry_safe=retry_safe,
                        idempotency_key=idempotency_key,
                        attempt_count=1,
                        started_at=current_time,
                        created_at=current_time,
                        updated_at=current_time,
                    )
                    db.add(invocation)
                    acquired = True
                else:
                    if invocation.tool_name != tool_name or not _same_json_value(invocation.arguments, arguments):
                        raise HTTPException(
                            status_code=409, detail='Tool call identity was reused with different input.'
                        )
                    if invocation.idempotency_key != idempotency_key:
                        raise HTTPException(status_code=409, detail='Tool retry policy changed during recovery.')
                    if invocation.retry_safe != retry_safe:
                        if (
                            invocation.status == 'pending'
                            and invocation.approval_status == 'approved'
                            and invocation.attempt_count == 0
                        ):
                            invocation.retry_safe = retry_safe
                        else:
                            raise HTTPException(status_code=409, detail='Tool retry policy changed during recovery.')
                    if invocation.status == 'pending' and (retry_safe or invocation.approval_status == 'approved'):
                        invocation.status = 'running'
                        invocation.attempt_count += 1
                        invocation.started_at = current_time
                        invocation.updated_at = current_time
                        acquired = True
                if acquired:
                    self._append_event_in_transaction(
                        db,
                        turn,
                        'tool.started' if invocation.attempt_count == 1 else 'tool.retried',
                        {
                            'call_id': call_id,
                            'tool_name': tool_name,
                            'attempt': invocation.attempt_count,
                        },
                    )
            await db.refresh(invocation)
            return invocation, acquired

    async def record_tool_approval(
        self,
        turn_id: str,
        *,
        owner_id: str,
        call_id: str,
        tool_name: str,
        arguments: dict,
        decision: str,
        approved_by: str,
        retry_safe: bool,
        idempotency_key: str,
        execution_attempt: int | None = None,
    ) -> AgentToolInvocation:
        if decision not in {'approved', 'rejected'}:
            raise ValueError('tool approval decision must be approved or rejected')
        if not call_id or not tool_name or not isinstance(arguments, dict):
            raise ValueError('call_id, tool_name, and object arguments are required')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                session = await db.get(AgentSession, turn.session_id)
                if session is None or session.owner_id != owner_id:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if execution_attempt is not None and (
                    type(execution_attempt) is not int or turn.attempts != execution_attempt
                    or turn.status != 'running' or turn.cancel_requested
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
                ):
                    raise StaleRunError()
                if turn.status not in {'running', 'waiting_approval', 'interrupted'}:
                    raise HTTPException(status_code=409, detail='Agent turn is not awaiting tool approval.')

                invocation = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn.id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if invocation is None:
                    invocation = AgentToolInvocation(
                        id=str(uuid4()),
                        session_id=turn.session_id,
                        turn_id=turn.id,
                        call_id=call_id,
                        tool_name=tool_name,
                        arguments=arguments,
                        status='pending' if decision == 'approved' else 'failed',
                        retry_safe=retry_safe,
                        idempotency_key=idempotency_key,
                        attempt_count=0,
                        approval_status=decision,
                        approved_by=approved_by,
                        error={'code': 'tool_rejected'} if decision == 'rejected' else None,
                        completed_at=utcnow() if decision == 'rejected' else None,
                        created_at=utcnow(),
                        updated_at=utcnow(),
                    )
                    db.add(invocation)
                else:
                    if invocation.tool_name != tool_name or not _same_json_value(invocation.arguments, arguments):
                        raise HTTPException(
                            status_code=409, detail='Tool call identity was reused with different input.'
                        )
                    if invocation.approval_status == decision:
                        await db.refresh(invocation)
                        return invocation
                    if invocation.status not in {'pending', 'waiting_approval'}:
                        raise HTTPException(status_code=409, detail='Tool invocation can no longer be approved.')
                    invocation.status = 'pending' if decision == 'approved' else 'failed'
                    invocation.approval_status = decision
                    invocation.approved_by = approved_by
                    invocation.error = {'code': 'tool_rejected'} if decision == 'rejected' else None
                    invocation.completed_at = utcnow() if decision == 'rejected' else None
                    invocation.updated_at = utcnow()
                self._append_event_in_transaction(
                    db,
                    turn,
                    f'tool.{decision}',
                    {'call_id': call_id, 'tool_name': tool_name, 'approved_by': approved_by},
                )
            await db.refresh(invocation)
            return invocation

    async def complete_tool_call(
        self,
        turn_id: str,
        call_id: str,
        result_data: Any,
        *,
        attempt: int,
        result_artifact_id: str | None = None,
    ) -> AgentToolInvocation:
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                invocation = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if invocation is None:
                    raise HTTPException(status_code=404, detail='Tool invocation not found.')
                if invocation.attempt_count != attempt:
                    raise HTTPException(status_code=409, detail='Tool invocation attempt is stale.')
                if invocation.status == 'outcome_unknown':
                    raise HTTPException(status_code=409, detail='Unknown tool outcome requires reconciliation.')
                if invocation.status != 'succeeded':
                    if invocation.status != 'running':
                        raise HTTPException(status_code=409, detail='Tool invocation is not running.')
                    invocation.status = 'succeeded'
                    invocation.result_data = result_data
                    invocation.result_artifact_id = result_artifact_id
                    invocation.completed_at = utcnow()
                    invocation.updated_at = invocation.completed_at
                    if turn:
                        self._append_event_in_transaction(
                            db,
                            turn,
                            'tool.completed',
                            {
                                'call_id': call_id,
                                'artifact_id': result_artifact_id,
                            },
                        )
            await db.refresh(invocation)
            return invocation

    async def fail_tool_call(
        self, turn_id: str, call_id: str, error: dict, *, attempt: int, uncertain: bool = False
    ) -> AgentToolInvocation:
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                invocation = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if invocation is None:
                    raise HTTPException(status_code=404, detail='Tool invocation not found.')
                if invocation.attempt_count != attempt:
                    raise HTTPException(status_code=409, detail='Tool invocation attempt is stale.')
                if invocation.status != 'running':
                    raise HTTPException(status_code=409, detail='Tool invocation is not running.')
                invocation.status = 'outcome_unknown' if uncertain else 'failed'
                invocation.error = error
                invocation.completed_at = utcnow()
                invocation.updated_at = invocation.completed_at
                if turn:
                    if uncertain:
                        turn.status = 'paused'
                        turn.worker_id = None
                        turn.lease_until = None
                    self._append_event_in_transaction(
                        db,
                        turn,
                        'tool.outcome_unknown' if uncertain else 'tool.failed',
                        {'call_id': call_id, 'tool_name': invocation.tool_name, 'error': error},
                    )
            await db.refresh(invocation)
            return invocation

    async def release_tool_call_for_retry(
        self, turn_id: str, call_id: str, error: dict, *, attempt: int
    ) -> AgentToolInvocation:
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                invocation = await db.scalar(
                    select(AgentToolInvocation)
                    .where(AgentToolInvocation.turn_id == turn_id, AgentToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if invocation is None:
                    raise HTTPException(status_code=404, detail='Tool invocation not found.')
                if invocation.attempt_count != attempt:
                    raise HTTPException(status_code=409, detail='Tool invocation attempt is stale.')
                if not invocation.retry_safe:
                    raise HTTPException(status_code=409, detail='Only retry-safe tool calls can be released.')
                if invocation.status == 'running':
                    invocation.status = 'pending'
                    invocation.error = error
                    invocation.started_at = None
                    invocation.updated_at = utcnow()
                    if turn:
                        turn.status = 'interrupted'
                        turn.worker_id = None
                        turn.lease_until = None
                        self._append_event_in_transaction(
                            db, turn, 'tool.retry_scheduled', {'call_id': call_id, 'error': error}
                        )
            await db.refresh(invocation)
            return invocation

    async def get_tool_call(self, turn_id: str, call_id: str) -> AgentToolInvocation | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentToolInvocation).where(
                    AgentToolInvocation.turn_id == turn_id,
                    AgentToolInvocation.call_id == call_id,
                )
            )
