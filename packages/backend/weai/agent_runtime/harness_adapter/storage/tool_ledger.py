"""Tool invocation ledger and quarantine reconciliation operations."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from harness.seams.types import ToolInvocationRecord
from sqlalchemy import select

from ...models import AgentSession, AgentToolInvocation, AgentTurn, utcnow
from .errors import (
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    SessionNotFoundError,
    StorageAccessError,
)
from .mappers import _invocation_to_record, _json_safe


def _split_invocation_key(invocation_key: str) -> tuple[str, str]:
    if ':' not in invocation_key:
        raise ValueError(f'Invalid invocation_key: {invocation_key!r}')
    run_id, call_id = invocation_key.split(':', 1)
    return run_id, call_id


class ToolLedgerStorageMixin:
    """Durable tool invocation claim, completion, failure, and quarantine methods."""

    repository: Any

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

    async def list_quarantined_invocations(
        self,
        run_id: str,
        *,
        owner_id: str | None = None,
    ) -> tuple[ToolInvocationRecord, ...]:
        """List quarantined outcome_unknown tool invocations for run_id."""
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
                select(AgentToolInvocation)
                .where(
                    AgentToolInvocation.turn_id == run_id,
                    AgentToolInvocation.status == 'outcome_unknown',
                )
                .order_by(AgentToolInvocation.created_at.asc())
            )
            return tuple(_invocation_to_record(row) for row in rows)
