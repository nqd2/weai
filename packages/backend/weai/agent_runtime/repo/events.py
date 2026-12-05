"""Event log, replay paging, and checkpoint persistence for AgentRepository."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AgentCheckpoint, AgentEvent, AgentTurn, utcnow
from .common import StaleRunError, _require_current_run, _utc_datetime


class EventRepoMixin:
    """Durable event appending, replay paging, publication tracking, and checkpoints."""

    async def append_event(
        self, turn_id: str, event_type: str, payload: dict, *, run_attempt: int | None = None
    ) -> AgentEvent:
        if not event_type or len(event_type) > 96:
            raise ValueError('event_type must contain 1 to 96 characters')
        if not isinstance(payload, dict):
            raise ValueError('event payload must be an object')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if run_attempt is not None and (
                    type(run_attempt) is not int or turn.attempts != run_attempt or turn.status != 'running'
                    or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
                ):
                    raise StaleRunError()
                event = self._append_event_in_transaction(db, turn, event_type, payload)
            await db.refresh(event)
            return event

    @staticmethod
    def _append_event_in_transaction(db: AsyncSession, turn: AgentTurn, event_type: str, payload: dict) -> AgentEvent:
        sequence = turn.next_event_sequence
        turn.next_event_sequence += 1
        turn.updated_at = utcnow()
        event = AgentEvent(
            id=str(uuid4()),
            session_id=turn.session_id,
            turn_id=turn.id,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
            created_at=utcnow(),
        )
        db.add(event)
        return event

    async def list_events(self, turn_id: str, *, after_sequence: int = 0, limit: int = 500) -> list[AgentEvent]:
        limit = max(1, min(int(limit), 1000))
        async with self._session_factory() as db:
            result = await db.scalars(
                select(AgentEvent)
                .where(AgentEvent.turn_id == turn_id, AgentEvent.sequence > max(0, after_sequence))
                .order_by(AgentEvent.sequence)
                .limit(limit)
            )
            return list(result)

    async def get_event_page(self, turn_id: str, *, after_sequence: int = 0, limit: int = 200) -> dict[str, Any]:
        """Read a durable, ordered event page and report when replay needs a state snapshot."""
        cursor = max(0, int(after_sequence))
        limit = max(1, min(int(limit), 1000))
        async with self._session_factory() as db:
            turn = await db.get(AgentTurn, turn_id)
            if turn is None:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            latest_sequence = max(0, turn.next_event_sequence - 1)
            first_sequence = await db.scalar(
                select(func.min(AgentEvent.sequence)).where(
                    AgentEvent.turn_id == turn_id, AgentEvent.sequence <= latest_sequence
                )
            )
            result = await db.scalars(
                select(AgentEvent)
                .where(
                    AgentEvent.turn_id == turn_id,
                    AgentEvent.sequence > cursor,
                    AgentEvent.sequence <= latest_sequence,
                )
                .order_by(AgentEvent.sequence)
                .limit(limit)
            )
            events = list(result)

        expected = cursor + 1
        gap_detected = bool(first_sequence is not None and cursor < first_sequence - 1)
        for event in events:
            if event.sequence != expected:
                gap_detected = True
            expected = event.sequence + 1
        if not events and cursor < latest_sequence:
            gap_detected = True
        last_sequence = events[-1].sequence if events else cursor
        return {
            'events': events,
            'first_available_sequence': first_sequence,
            'latest_sequence': latest_sequence,
            # A status snapshot does not contain unreturned client events. Never
            # advance the cursor past events this page did not return.
            'next_after_sequence': last_sequence,
            'has_more': last_sequence < latest_sequence,
            'gap_detected': gap_detected,
            'snapshot_required': gap_detected,
        }

    async def mark_event_published(self, event_id: str) -> bool:
        async with self._session_factory() as db:
            async with db.begin():
                result = await db.execute(
                    update(AgentEvent)
                    .where(AgentEvent.id == event_id, AgentEvent.published_at.is_(None))
                    .values(published_at=utcnow())
                )
                return result.rowcount == 1

    async def save_checkpoint(
        self, turn_id: str, data: dict, *, kind: str = 'turn', run_attempt: int | None = None
    ) -> AgentCheckpoint:
        if not isinstance(data, dict):
            raise ValueError('checkpoint data must be an object')
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                if turn is None:
                    raise HTTPException(status_code=404, detail='Agent turn not found.')
                if run_attempt is not None:
                    _require_current_run(turn, run_attempt)
                turn.checkpoint_version += 1
                turn.updated_at = utcnow()
                checkpoint = AgentCheckpoint(
                    id=str(uuid4()),
                    session_id=turn.session_id,
                    turn_id=turn.id,
                    version=turn.checkpoint_version,
                    kind=kind,
                    data=data,
                    created_at=utcnow(),
                )
                db.add(checkpoint)
            await db.refresh(checkpoint)
            return checkpoint

    async def latest_checkpoint(self, turn_id: str, *, kind: str | None = None) -> AgentCheckpoint | None:
        async with self._session_factory() as db:
            query = select(AgentCheckpoint).where(AgentCheckpoint.turn_id == turn_id)
            if kind is not None:
                query = query.where(AgentCheckpoint.kind == kind)
            return await db.scalar(query.order_by(AgentCheckpoint.version.desc()).limit(1))
