"""Canonical coordinator for durable chat turns and tool execution."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException
from starlette.responses import Response, StreamingResponse

from . import runtime_factory
from .artifacts import AgentArtifactStore
from .contracts import (
    CURRENT_ENGINE_TYPE,
    CURRENT_ENGINE_VERSION,
    ConversationEngineBinding,
    RunBinding,
    validate_checkpoint_binding,
)
from .outputs import ToolOutputManager
from .payload_utils import (
    _chat_start_idempotency_key,
    _error_payload,
    _initial_task_state,
    _json_safe,
    _latest_user_text,
)
from .repository import AgentRepository, StaleRunError
from .stream_tracker import StreamTrackerMixin
from .tool_lifecycle import ToolLifecycleMixin, _configured_tool_output_limit


class AgentRuntime(ToolLifecycleMixin, StreamTrackerMixin):
    def __init__(
        self,
        repository: AgentRepository,
        *,
        artifact_store: AgentArtifactStore | None = None,
        output_manager: ToolOutputManager | None = None,
        worker_id: str | None = None,
        lease_seconds: int = 90,
        engine_binding: ConversationEngineBinding | None = None,
    ):
        self.repository = repository
        self.engine_binding = engine_binding or ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION)
        self.artifact_store = artifact_store
        self.output_manager = output_manager or ToolOutputManager(_configured_tool_output_limit())
        self.worker_id = worker_id or f'chat-{uuid.uuid4()}'
        self.lease_seconds = max(15, lease_seconds)

    @staticmethod
    def resolve_engine_binding(
        *,
        session: Any | None = None,
        existing_binding: ConversationEngineBinding | None = None,
        engine_type: str | None = None,
        engine_version: str | None = None,
        strict_existing: bool = False,
    ) -> ConversationEngineBinding:
        """Resolve immutable engine binding; existing conversations stay on their pinned engine."""
        return runtime_factory.resolve_engine_binding(
            session=session,
            existing_binding=existing_binding,
            engine_type=engine_type,
            engine_version=engine_version,
            strict_existing=strict_existing,
        )

    @classmethod
    def configured_engine(
        cls,
        *,
        engine_type: str | None = None,
        engine_version: str | None = None,
        session: Any | None = None,
        repository: AgentRepository | None = None,
        **kwargs: Any,
    ) -> Any:
        """Return the runtime instance bound to ``session`` or selected for a new conversation."""
        return runtime_factory.configured_engine(
            cls,
            engine_type=engine_type,
            engine_version=engine_version,
            session=session,
            repository=repository,
            **kwargs,
        )

    @classmethod
    def configured(cls) -> AgentRuntime:
        return runtime_factory.configured(cls)

    @classmethod
    def v2_configured(cls) -> Any:
        return runtime_factory.v2_configured()

    async def start(self, **kwargs: Any) -> Any:
        """Create or idempotently return the run owned by this execution engine."""
        return await self.run_chat_turn(**kwargs)

    async def stream(self, turn_id: str, *, owner_id: str, after_sequence: int = 0, limit: int = 200) -> dict:
        status = await self.repository.get_turn_status(turn_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        page = await self.repository.get_event_page(turn_id, after_sequence=after_sequence, limit=limit)
        # A persisted client event may contain only an oversized-payload marker
        # even when all sequence numbers are present. Surface that to replay
        # callers as well as the per-event marker.
        if any(
            event.event_type.startswith('client.')
            and isinstance(event.payload, dict)
            and event.payload.get('snapshot_required') is True
            for event in page['events']
        ):
            page['snapshot_required'] = True
        if page['snapshot_required']:
            # Events can be appended after the initial ownership/status read.
            # Re-read so the status watermark does not predate the replay page.
            status = await self.repository.get_turn_status(turn_id, owner_id=owner_id)
            if status is None:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            page['snapshot'] = status
        return page

    async def get_status(self, turn_id: str, *, owner_id: str) -> dict:
        status = await self.repository.get_turn_status(turn_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        return status

    async def cancel(self, turn_id: str, *, owner_id: str) -> dict:
        turn = await self.repository.request_cancel_turn(turn_id, owner_id=owner_id)
        if turn.status == 'cancelled':
            session = await self.repository.get_turn_session(turn.session_id)
            if session:
                await self._update_task_status(session.id, owner_id, turn.id, 'cancelled', run_attempt=turn.attempts)
        status = await self.repository.get_turn_status(turn_id, owner_id=owner_id)
        return status or {'turn_id': turn.id, 'status': turn.status}

    async def _existing_run_status(self, turn, *, owner_id: str, metadata: dict) -> dict:
        """Return the durable receipt for an idempotent start without rerunning effects."""
        status = await self.repository.get_turn_status(turn.id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        binding = status['run_binding']
        metadata['agent_turn_id'] = turn.id
        metadata['agent_session_id'] = turn.session_id
        metadata['agent_run_id'] = binding['engine_run_id']
        metadata['agent_thread_id'] = binding['engine_thread_id']
        metadata['agent_run_binding'] = binding
        return {**status, 'idempotent_replay': True}

    async def resume(
        self,
        turn_id: str,
        *,
        owner_id: str,
        handler: Callable[[], Awaitable[Any]],
        request_payload: dict | None = None,
        metadata: dict | None = None,
    ) -> Any:
        """Resume one pinned run; caller rebuilds its request adapter around the stored run."""
        turn = await self.repository.get_owned_turn(turn_id, owner_id=owner_id)
        if turn is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        session = await self.repository.get_turn_session(turn.session_id)
        if session is None or ConversationEngineBinding.from_session(session) != self.engine_binding:
            raise HTTPException(
                status_code=409,
                detail={
                    'code': 'runtime_binding_mismatch',
                    'message': 'Run is bound to another execution engine.',
                },
            )
        checkpoint = await self.repository.latest_checkpoint(turn.id)
        if checkpoint is not None:
            validate_checkpoint_binding(checkpoint, self.engine_binding)
        if (
            turn.status not in {'waiting_approval', 'waiting_user_input', 'interrupted', 'paused'}
            or turn.cancel_requested
        ):
            raise HTTPException(status_code=409, detail='Agent turn cannot be resumed in its current state.')
        if await self.repository.has_unknown_tool_outcomes(turn.id):
            raise HTTPException(status_code=409, detail='An unknown external tool outcome blocks resume.')
        if not turn.chat_message_id:
            raise HTTPException(status_code=409, detail='Run has no resumable chat message identity.')
        return await self.run_chat_turn(
            owner_id=owner_id,
            chat_id=session.chat_id,
            chat_message_id=turn.chat_message_id,
            user_message_id=turn.user_message_id,
            model_id=turn.model_id,
            request_payload=request_payload if request_payload is not None else turn.request_payload,
            metadata=metadata if metadata is not None else {},
            parent_session_id=session.parent_session_id,
            resume_turn_id=turn.id,
            handler=handler,
        )

    async def run_chat_turn(
        self,
        *,
        owner_id: str,
        chat_id: str | None,
        chat_message_id: str | None,
        user_message_id: str | None,
        model_id: str | None,
        request_payload: dict,
        metadata: dict,
        handler: Callable[[], Awaitable[Any]],
        parent_session_id: str | None = None,
        resume_turn_id: str | None = None,
    ) -> Any:
        safe_payload = _json_safe(request_payload)
        # The HTTP dispatcher allocates a task per delivery, including retries.
        # It identifies execution, not the user's idempotent request.
        if isinstance(safe_payload.get('metadata'), dict):
            safe_payload['metadata'].pop('task_id', None)
        session = await self.repository.get_session_for_chat(chat_id, owner_id=owner_id) if chat_id else None
        if session is None:
            session = await self.repository.create_session(
                owner_id,
                chat_id,
                parent_session_id=parent_session_id,
                task_state=_initial_task_state(safe_payload, user_message_id),
                engine_binding=self.engine_binding,
            )
        elif ConversationEngineBinding.from_session(session) != self.engine_binding:
            raise HTTPException(
                status_code=409,
                detail={
                    'code': 'runtime_binding_mismatch',
                    'message': (
                        'This conversation is pinned to another execution engine and cannot be switched between turns.'
                    ),
                },
            )

        approval_resume_requested = bool(metadata.get('tool_approval_resume'))
        resume_requested = resume_turn_id is not None or approval_resume_requested
        turn = None
        if resume_turn_id:
            turn = await self.repository.get_owned_turn(resume_turn_id, owner_id=owner_id)
            if turn is None or turn.session_id != session.id or turn.chat_message_id != chat_message_id:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            if turn.status not in {'waiting_approval', 'waiting_user_input', 'interrupted', 'paused'}:
                raise HTTPException(status_code=409, detail='Agent turn cannot be resumed in its current state.')
        elif approval_resume_requested and chat_message_id:
            turn = await self.repository.find_resumable_turn(session.id, chat_message_id)
            if turn is None:
                raise HTTPException(status_code=409, detail='No resumable run exists for this approval.')
        if turn is None:
            continuation_id = metadata.get('continuation_id')
            if continuation_id:
                from uuid import UUID

                try:
                    continuation_id = str(UUID(continuation_id))
                except (ValueError, TypeError, AttributeError) as exc:
                    raise HTTPException(status_code=400, detail='Invalid continuation_id.') from exc
                if metadata.get('assistant_message_id') != chat_message_id or not chat_message_id:
                    raise HTTPException(status_code=400, detail='Continuation must target the assistant message.')
            turn = await self.repository.create_turn(
                session.id,
                safe_payload,
                model_id=model_id,
                chat_message_id=chat_message_id,
                user_message_id=user_message_id,
                idempotency_key=_chat_start_idempotency_key(chat_message_id, user_message_id, continuation_id),
                continuation=bool(continuation_id),
            )
        if turn.status in {'waiting_approval', 'waiting_user_input', 'paused'} and not resume_requested:
            return await self._existing_run_status(turn, owner_id=owner_id, metadata=metadata)
        try:
            claimed = await self.repository.claim_turn_by_id(
                turn.id, self.worker_id, lease_seconds=self.lease_seconds
            )
        except HTTPException as exc:
            if exc.status_code == 409 and exc.detail == 'Agent turn cannot be claimed in its current state.':
                return await self._existing_run_status(turn, owner_id=owner_id, metadata=metadata)
            raise
        run_binding = RunBinding.from_records(session, claimed)
        metadata['agent_turn_id'] = claimed.id
        metadata['agent_session_id'] = session.id
        metadata['agent_run_id'] = run_binding.engine_run_id
        metadata['agent_thread_id'] = run_binding.engine_thread_id
        metadata['agent_run_binding'] = run_binding.as_dict()
        metadata['agent_turn_attempt'] = claimed.attempts
        checkpoint = await self.repository.save_checkpoint(
            claimed.id,
            {
                'schema_version': 1,
                'stage': 'request_prepared',
                'message_id': chat_message_id,
                'user_message_id': user_message_id,
                'request_payload': safe_payload,
                'run_binding': run_binding.as_dict(),
            },
            kind='request',
            run_attempt=claimed.attempts,
        )
        await self.repository.update_session_turn_status(
            session.id,
            owner_id=owner_id,
            turn_id=claimed.id,
            status='in_progress',
            run_attempt=claimed.attempts,
            objective=_latest_user_text(safe_payload),
            user_message_id=user_message_id,
        )

        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(self._heartbeat(claimed.id, claimed.attempts, heartbeat_stop))
        try:
            result = await self._run_handler_until_cancelled(handler, claimed.id)
            if metadata.get('agent_error'):
                await self._fail_turn(claimed.id, metadata['agent_error'], run_attempt=claimed.attempts)
                current = await self.repository.get_turn(claimed.id)
                await self._update_task_status(
                    session.id, owner_id, claimed.id, current.status if current else 'failed', run_attempt=claimed.attempts
                )
            elif isinstance(result, Response) and result.status_code >= 400:
                await self._fail_turn(
                    claimed.id,
                    {'code': 'chat_response_error', 'status_code': result.status_code},
                    run_attempt=claimed.attempts,
                )
                current = await self.repository.get_turn(claimed.id)
                await self._update_task_status(
                    session.id, owner_id, claimed.id, current.status if current else 'failed', run_attempt=claimed.attempts
                )
            elif isinstance(result, StreamingResponse):
                return await self._track_stream(
                    result, claimed.id, claimed.attempts, owner_id, session.id, heartbeat_stop, heartbeat_task, metadata
                )
            elif (
                (isinstance(result, dict) and result.get('paused'))
                or metadata.get('agent_waiting_user_input')
                or metadata.get('agent_waiting_approval')
                or metadata.get('resource_pending_wait')
            ):
                waiting_input = metadata.get('agent_waiting_user_input')
                pending_wait = metadata.get('resource_pending_wait')
                wait_status = (
                    'waiting_user_input'
                    if waiting_input
                    else 'paused'
                    if pending_wait
                    else 'waiting_approval'
                )
                await self.repository.set_turn_status(
                    claimed.id,
                    wait_status,
                    event_type=f'turn.{wait_status}',
                    payload={
                        'turn_id': claimed.id, 'message_id': chat_message_id,
                        **({'call_id': waiting_input['call_id']} if waiting_input else {}),
                        **({'resource_pending_wait': pending_wait} if pending_wait else {}),
                    },
                    run_attempt=claimed.attempts,
                )
                await self._update_task_status(
                    session.id, owner_id, claimed.id, wait_status, run_attempt=claimed.attempts
                )
            elif await self.repository.has_unresolved_tool_calls(claimed.id):
                await self.repository.set_turn_status(
                    claimed.id,
                    'waiting_approval',
                    event_type='turn.waiting_approval',
                    payload={'turn_id': claimed.id, 'message_id': chat_message_id},
                    run_attempt=claimed.attempts,
                )
                await self._update_task_status(session.id, owner_id, claimed.id, 'waiting_approval', run_attempt=claimed.attempts)
            else:
                await self.repository.complete_turn(
                    claimed.id,
                    run_attempt=claimed.attempts,
                    result={'message_id': chat_message_id, 'checkpoint_version': checkpoint.version},
                )
                await self._update_task_status(session.id, owner_id, claimed.id, 'completed', run_attempt=claimed.attempts)
            return result
        except asyncio.CancelledError:
            unknown = await self.repository.interrupt_running_tool_calls(claimed.id, run_attempt=claimed.attempts)
            cancel_requested = await self.repository.is_cancel_requested(claimed.id)
            final_status = 'paused' if unknown else 'cancelled' if cancel_requested else 'interrupted'
            await self.repository.set_turn_status(
                claimed.id,
                final_status,
                event_type='turn.recovery_required' if unknown else 'turn.cancelled' if cancel_requested else 'turn.interrupted',
                payload={'turn_id': claimed.id, 'reason': 'request_cancelled'},
                run_attempt=claimed.attempts,
            )
            await self._update_task_status(session.id, owner_id, claimed.id, final_status, run_attempt=claimed.attempts)
            raise
        except BaseException as error:
            if isinstance(error, StaleRunError):
                raise
            await self._fail_turn(claimed.id, _error_payload(error), run_attempt=claimed.attempts)
            current = await self.repository.get_turn(claimed.id)
            await self._update_task_status(session.id, owner_id, claimed.id, current.status if current else 'failed', run_attempt=claimed.attempts)
            raise
        finally:
            if not isinstance(locals().get('result'), StreamingResponse):
                heartbeat_stop.set()
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

    async def _fail_turn(self, turn_id: str, error: dict, *, run_attempt: int) -> None:
        turn = await self.repository.get_turn(turn_id)
        if turn and turn.status not in {'completed', 'failed', 'cancelled'}:
            if await self.repository.has_unresolved_tool_calls(turn_id):
                unknown = await self.repository.has_unknown_tool_outcomes(turn_id)
                await self.repository.set_turn_status(
                    turn_id,
                    'paused' if unknown else 'interrupted',
                    event_type='turn.recovery_required' if unknown else 'turn.interrupted',
                    payload={'turn_id': turn_id, 'error': error},
                    run_attempt=run_attempt,
                )
                return
            await self.repository.set_turn_status(
                turn_id,
                'failed',
                event_type='turn.failed',
                payload={'turn_id': turn_id, 'error': error},
                error=error,
                run_attempt=run_attempt,
            )

    async def _update_task_status(
        self, session_id: str, owner_id: str, turn_id: str, status: str, *, run_attempt: int
    ) -> None:
        await self.repository.update_session_turn_status(
            session_id,
            owner_id=owner_id,
            turn_id=turn_id,
            status=status,
            run_attempt=run_attempt,
        )
