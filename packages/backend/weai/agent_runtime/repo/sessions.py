"""Session persistence operations for AgentRepository."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from ..contracts import ConversationEngineBinding
from ..models import AgentSession, AgentTurn, utcnow
from .common import StaleRunError


class SessionRepoMixin:
    """Session creation, lookup, and task-state updates."""

    async def create_session(
        self,
        owner_id: str,
        chat_id: str | None = None,
        *,
        parent_session_id: str | None = None,
        task_state: dict | None = None,
        engine_binding: ConversationEngineBinding | None = None,
    ) -> AgentSession:
        if chat_id is not None:
            async with self._session_factory() as db:
                existing = await db.scalar(
                    select(AgentSession).where(AgentSession.owner_id == owner_id, AgentSession.chat_id == chat_id)
                )
                if existing:
                    return existing

        session = AgentSession(
            id=str(uuid4()),
            owner_id=owner_id,
            chat_id=chat_id,
            parent_session_id=parent_session_id,
            engine_type=(engine_binding or ConversationEngineBinding()).engine_type,
            engine_version=(engine_binding or ConversationEngineBinding()).engine_version,
            status='active',
            next_turn_sequence=1,
            task_state=task_state,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        async with self._session_factory() as db:
            db.add(session)
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                if chat_id is None:
                    raise
                existing = await db.scalar(
                    select(AgentSession).where(AgentSession.owner_id == owner_id, AgentSession.chat_id == chat_id)
                )
                if existing:
                    return existing
                raise
            await db.refresh(session)
        return session

    async def get_session(self, session_id: str, *, owner_id: str) -> AgentSession | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentSession).where(AgentSession.id == session_id, AgentSession.owner_id == owner_id)
            )

    async def get_session_for_chat(self, chat_id: str, *, owner_id: str) -> AgentSession | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentSession).where(AgentSession.chat_id == chat_id, AgentSession.owner_id == owner_id)
            )

    async def get_turn_session(self, session_id: str) -> AgentSession | None:
        async with self._session_factory() as db:
            return await db.get(AgentSession, session_id)

    async def update_session_task_state(self, session_id: str, *, owner_id: str, task_state: dict) -> bool:
        async with self._session_factory() as db:
            result = await db.execute(
                update(AgentSession)
                .where(AgentSession.id == session_id, AgentSession.owner_id == owner_id)
                .values(task_state=task_state, updated_at=utcnow())
            )
            await db.commit()
            return bool(result.rowcount)

    async def update_session_turn_status(
        self,
        session_id: str,
        *,
        owner_id: str,
        turn_id: str,
        status: str,
        run_attempt: int,
        objective: str | None = None,
        user_message_id: str | None = None,
    ) -> bool:
        async with self._session_factory() as db:
            async with db.begin():
                turn = await db.scalar(select(AgentTurn).where(AgentTurn.id == turn_id).with_for_update())
                session = await db.scalar(
                    select(AgentSession)
                    .where(AgentSession.id == session_id, AgentSession.owner_id == owner_id)
                    .with_for_update()
                )
                if session is None or turn is None or turn.session_id != session_id:
                    return False
                expected_status = 'running' if status == 'in_progress' else status
                if type(run_attempt) is not int or turn.attempts != run_attempt or turn.status != expected_status:
                    raise StaleRunError()
                state = dict(session.task_state) if isinstance(session.task_state, dict) else {}
                active = set(state.get('active_turn_ids') or [])
                if status == 'in_progress':
                    active.add(turn_id)
                else:
                    active.discard(turn_id)
                state['active_turn_ids'] = sorted(active)
                state['active_turn_id'] = (
                    turn_id if status == 'in_progress' else (sorted(active)[0] if active else None)
                )
                state['status'] = 'in_progress' if active else status
                if objective is not None:
                    state['objective'] = objective
                if user_message_id:
                    state['latest_user_message_id'] = user_message_id
                state['updated_at'] = utcnow().isoformat()
                session.task_state = state
                session.updated_at = utcnow()
            return True
