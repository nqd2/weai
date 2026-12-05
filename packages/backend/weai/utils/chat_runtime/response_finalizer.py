"""Chat response finalization, event publishing, DB persistence, and cancellation handling."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import Request
from starlette.responses import StreamingResponse

from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.models.users import UserModel
from weai.socket.emitter import get_event_emitter
from weai.tasks import clear_response_stream
from weai.utils.audit import log_model_usage
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.chat_runtime.background_tasks import background_tasks_handler
from weai.utils.chat_runtime.code_interpreter_loop import run_code_interpreter_loop
from weai.utils.chat_runtime.non_streaming_response import (
    NonStreamingResponseAdapters,
    handle_non_streaming_response,
)
from weai.utils.chat_runtime.resource_execution import resource_task_state_metadata
from weai.utils.chat_runtime.stream_consumer import stream_body_handler
from weai.utils.chat_runtime.stream_state import (
    StreamExecutionState,
    mark_stream_output_incomplete,
    update_assistant_message_from_stream,
)
from weai.utils.chat_runtime.tool_loop import run_tool_loop
from weai.utils.message_tree import get_output_text
from weai.utils.oauth.sso_manager import get_system_oauth_token
from weai.utils.response import convert_responses_stream_to_chat_completions

log = logging.getLogger(__name__)


async def publish_chat_finished_event(
    request: Request, user: UserModel, metadata: dict, title: str, content: str, output: list | None = None
) -> None:
    chat_id = metadata.get('chat_id')
    if getattr(request.state, 'internal', False) is True or not is_saved_chat_id(chat_id):
        return

    content = content or get_output_text(output)
    weai_url = await Config.get('weai.url')
    await publish_event(
        request,
        EVENTS.CHAT_FINISHED,
        actor=user,
        subject_id=chat_id,
        subject_type='chat',
        data={
            'user_id': user.id,
            'chat_id': chat_id,
            'message_id': metadata.get('message_id'),
            'model_id': metadata.get('model_id'),
            'title': title,
            'url': f'{weai_url}/c/{chat_id}' if weai_url else f'/c/{chat_id}',
            'message': content,
        },
        message=title or 'Chat finished',
    )
    event_emitter = await get_event_emitter(metadata, update_db=False)
    if event_emitter:
        folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, metadata.get('user_id'))
        await event_emitter({'type': 'chat:list', 'data': {'chat_id': chat_id, 'folder_id': folder_id}})


async def publish_chat_failed_event(request: Request, user: UserModel, metadata: dict, error: str) -> None:
    chat_id = metadata.get('chat_id')
    if getattr(request.state, 'internal', False) is True or not is_saved_chat_id(chat_id):
        return

    weai_url = await Config.get('weai.url')
    await publish_event(
        request,
        EVENTS.CHAT_FAILED,
        actor=user,
        subject_id=chat_id,
        subject_type='chat',
        data={
            'user_id': user.id,
            'chat_id': chat_id,
            'message_id': metadata.get('message_id'),
            'model_id': metadata.get('model_id'),
            'url': f'{weai_url}/c/{chat_id}' if weai_url else f'/c/{chat_id}',
            'message': error,
        },
        message='Chat failed',
    )


async def _noop_outlet_filter_handler(_ctx: dict) -> None:
    return None


async def non_streaming_chat_response_handler(response: Any, ctx: dict):
    adapters = NonStreamingResponseAdapters(
        log_model_usage=log_model_usage,
        is_saved_chat_id=is_saved_chat_id,
        upsert_message=Chats.upsert_message_to_chat_by_id_and_message_id,
        get_chat_title=Chats.get_chat_title_by_id,
        publish_finished_event=publish_chat_finished_event,
        publish_failed_event=publish_chat_failed_event,
        outlet_filter_handler=_noop_outlet_filter_handler,
        background_tasks_handler=background_tasks_handler,
        api_outlet_filters_enabled=False,
    )
    return await handle_non_streaming_response(response, ctx, adapters)


async def _finalize_completed_stream(state: StreamExecutionState, ctx: dict) -> None:
    for item in [*state.prior_output, *state.output]:
        if item.get('status') == 'in_progress':
            item['status'] = 'completed'

    current_output = state.full_output()
    if state.answer_gate:
        current_output = state.answer_gate.present(current_output, final=True)
    title = await Chats.get_chat_title_by_id(state.metadata['chat_id']) if state.save_to_chat else ''
    pending_wait = state.metadata.get('resource_pending_wait') if state.save_to_chat else None
    if pending_wait:
        from weai.documents.resource_wait_watcher import build_initial_progress_receipt

        progress_receipt = build_initial_progress_receipt(pending_wait)
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            state.metadata['chat_id'],
            state.metadata['message_id'],
            {
                'done': False,
                'meta': {
                    **resource_task_state_metadata(state.metadata),
                    'resource_task_progress': progress_receipt,
                },
                'output': current_output,
            },
        )
        await clear_response_stream(state.request.app.state.redis, state.response_stream_task_id)
        await state.event_emitter(
            {
                'type': 'chat:completion',
                'data': {
                    'done': False,
                    'output': current_output,
                    'title': title,
                    'meta': {'resource_task_progress': progress_receipt},
                },
            }
        )
        await state.event_emitter({'type': 'chat:active', 'data': {'active': True}})
        return

    data = {
        'done': True,
        'output': current_output,
        'title': title,
        'meta': {'resource_task_progress': None},
        **({'usage': state.usage} if state.usage else {}),
    }

    if state.save_to_chat:
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            state.metadata['chat_id'],
            state.metadata['message_id'],
            {
                'done': True,
                'meta': {
                    'response_ended_at': time.time(),
                    **resource_task_state_metadata(state.metadata),
                    'resource_task_progress': None,
                },
                'output': current_output,
                **({'usage': state.usage} if state.usage else {}),
            },
        )

    await clear_response_stream(state.request.app.state.redis, state.response_stream_task_id)
    final_content = (
        get_output_text(current_output)
        if state.continuing or (state.answer_gate and state.answer_gate.active)
        else ''.join(state.content_parts)
    )
    await publish_chat_finished_event(
        state.request,
        state.user,
        state.metadata,
        title,
        final_content,
        current_output,
    )

    await state.event_emitter({'type': 'chat:completion', 'data': data})

    ctx['assistant_message'] = {
        'content': (
            get_output_text(current_output)
            if state.continuing or (state.answer_gate and state.answer_gate.active)
            else ''.join(state.content_parts) or get_output_text(current_output)
        ),
        'output': current_output,
        **({'usage': state.usage} if state.usage else {}),
        **({'finish_reason': state.finish_reason} if state.finish_reason else {}),
    }
    await background_tasks_handler(ctx)


async def _handle_cancelled_stream(state: StreamExecutionState, response: Any) -> None:
    log.warning('Task was cancelled!')

    if hasattr(response, 'body_iterator') and hasattr(response.body_iterator, 'aclose'):
        try:
            await asyncio.shield(response.body_iterator.aclose())
        except (asyncio.CancelledError, Exception):
            pass

    async def save_cancelled_state() -> None:
        cancelled_output = mark_stream_output_incomplete(state.full_output())
        await state.event_emitter({'type': 'chat:tasks:cancel', 'data': {'output': cancelled_output}})
        if state.save_to_chat:
            await Chats.upsert_message_to_chat_by_id_and_message_id(
                state.metadata['chat_id'],
                state.metadata['message_id'],
                {
                    'done': True,
                    'meta': {
                        'response_ended_at': time.time(),
                        **resource_task_state_metadata(state.metadata),
                    },
                    'output': cancelled_output,
                },
            )
        await clear_response_stream(state.request.app.state.redis, state.response_stream_task_id)

    try:
        await asyncio.shield(save_cancelled_state())
    except (asyncio.CancelledError, Exception):
        pass


async def streaming_chat_response_handler(response: Any, ctx: dict):
    request = ctx['request']
    user = ctx['user']
    metadata = ctx['metadata']
    events = ctx['events']
    event_emitter = ctx['event_emitter']
    event_caller = ctx['event_caller']

    extra_params = {
        '__event_emitter__': event_emitter,
        '__event_call__': event_caller,
        '__user__': user.model_dump() if isinstance(user, UserModel) else {},
        '__metadata__': metadata,
        '__oauth_token__': await get_system_oauth_token(request, user),
        '__request__': request,
        '__model__': ctx['model'],
        '__chat_id__': metadata.get('chat_id'),
        '__message_id__': metadata.get('message_id'),
    }

    if event_emitter:
        state = await StreamExecutionState.create(ctx)

        try:
            for event in state.events:
                await state.event_emitter({'type': 'chat:completion', 'data': event})
                if state.save_to_chat:
                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                        state.metadata['chat_id'],
                        state.metadata['message_id'],
                        {**event},
                    )

            try:
                state.current_usage = await stream_body_handler(state, response, state.form_data)
            finally:
                log_model_usage(state.request, state.user, state.form_data['model'], state.current_usage)
                if response.background:
                    await response.background()

            paused, messages = await run_tool_loop(state, stream_body_handler)
            if paused:
                return

            if state.detect_code_interpreter:
                await run_code_interpreter_loop(state, messages, stream_body_handler)

            await _finalize_completed_stream(state, ctx)
        except asyncio.CancelledError:
            await _handle_cancelled_stream(state, response)
            raise

        if response.background is not None:
            await response.background()
        return

    from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline
    from weai.utils.chat_runtime.stream_wrapper import (
        StreamWrapperAdapters,
        wrap_chat_completion_stream,
    )

    def resource_gate_requires_fallback(answer_gate):
        return ResourceRequestPipeline.decision(answer_gate.metadata).status != 'completed'

    async def _noop_process_filter_functions(**kwargs):
        return kwargs['form_data'], {}

    adapters = StreamWrapperAdapters(
        api_outlet_filters_enabled=False,
        filter_context_factory=object,
        process_filter_functions=_noop_process_filter_functions,
        get_sorted_filters=lambda *_args, **_kwargs: [],
        resource_gate_requires_fallback=resource_gate_requires_fallback,
        update_assistant_message_from_stream=update_assistant_message_from_stream,
        outlet_filter_handler=_noop_outlet_filter_handler,
        log_model_usage=log_model_usage,
        convert_responses_stream_to_chat_completions=convert_responses_stream_to_chat_completions,
        logger=log,
    )
    return await wrap_chat_completion_stream(
        response,
        ctx,
        events,
        [],
        extra_params,
        adapters,
    )


async def process_chat_response(response: Any, ctx: dict):
    if not isinstance(response, StreamingResponse):
        return await non_streaming_chat_response_handler(response, ctx)

    if not any(
        content_type in response.headers['Content-Type']
        for content_type in ['text/event-stream', 'application/x-ndjson']
    ):
        return response

    return await streaming_chat_response_handler(response, ctx)
