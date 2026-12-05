"""Build request-scoped context shared by chat response handlers."""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from weai.models.chats.repository import Chats
from weai.socket.emitter import get_event_call, get_event_emitter
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.chat_runtime.resource_execution import ResourceAnswerGate


def _response_context_adapters() -> ResponseContextAdapters:
    return ResponseContextAdapters(
        get_event_emitter=get_event_emitter,
        get_event_call=get_event_call,
        get_saved_message=Chats.get_message_by_id_and_message_id,
        is_saved_chat_id=is_saved_chat_id,
    )


async def get_event_emitter_and_caller(metadata: dict) -> tuple[Any, Any]:
    return await resolve_response_event_handlers(metadata, _response_context_adapters())


async def build_chat_response_context(
    request: Any,
    form_data: dict,
    user: Any,
    model: dict,
    metadata: dict,
    tasks: Any,
    events: list,
) -> dict:
    return await build_response_context(
        request,
        form_data,
        user,
        model,
        metadata,
        tasks,
        events,
        _response_context_adapters(),
    )


@dataclass(frozen=True)
class ResponseContextAdapters:
    """Application callbacks needed to prepare response state."""

    get_event_emitter: Callable[[dict], Awaitable[Any]]
    get_event_call: Callable[[dict], Awaitable[Any]]
    get_saved_message: Callable[[str, str], Awaitable[dict | None]]
    is_saved_chat_id: Callable[[str | None], bool] = is_saved_chat_id


async def resolve_response_event_handlers(metadata: dict, adapters: ResponseContextAdapters) -> tuple[Any, Any]:
    event_emitter = None
    event_caller = None
    if metadata.get('chat_id') and metadata.get('message_id'):
        event_emitter = await adapters.get_event_emitter(metadata)
        if event_emitter and metadata.get('agent_turn_id'):
            from weai.agent_runtime.runtime import AgentRuntime

            event_emitter = AgentRuntime.configured().wrap_event_emitter(
                str(metadata['agent_turn_id']),
                event_emitter,
                run_attempt=metadata.get('agent_turn_attempt'),
                message_id=metadata.get('message_id'),
            )
            durable_emitter = event_emitter

            async def track_response_error(event):
                # A handler may report an error to the UI and then return normally.
                # Keep the run outcome in sync with that terminal response error.
                if event.get('type') == 'chat:message:error':
                    error = (event.get('data') or {}).get('error') or {}
                    content = error.get('content', error) if isinstance(error, dict) else error
                    metadata['agent_error'] = (
                        copy.deepcopy(content) if isinstance(content, dict)
                        else {'code': 'chat_response_error', 'message': str(content)[:2000]}
                    )
                return await durable_emitter(event)

            event_emitter = track_response_error
    if metadata.get('session_id') and metadata.get('chat_id') and metadata.get('message_id'):
        event_caller = await adapters.get_event_call(metadata)
    return event_emitter, event_caller


async def build_response_context(
    request: Any,
    form_data: dict,
    user: Any,
    model: dict,
    metadata: dict,
    tasks: Any,
    events: list,
    adapters: ResponseContextAdapters,
) -> dict:
    event_emitter, event_caller = await resolve_response_event_handlers(metadata, adapters)
    answer_gate = ResourceAnswerGate(metadata)
    event_emitter = answer_gate.bind(event_emitter)
    assistant_message = None
    if metadata.get('assistant_message_id'):
        # Preserve the original output before request conversion strips it from temporary chats.
        if adapters.is_saved_chat_id(metadata.get('chat_id')):
            assistant_message = await adapters.get_saved_message(metadata['chat_id'], metadata['assistant_message_id'])
        elif form_data.get('messages') and form_data['messages'][-1].get('role') == 'assistant':
            assistant_message = form_data['messages'][-1]
    return {
        'request': request,
        'form_data': form_data,
        'user': user,
        'model': model,
        'metadata': metadata,
        'tasks': tasks,
        'events': events,
        'event_emitter': event_emitter,
        'event_caller': event_caller,
        'resource_answer_gate': answer_gate,
        'assistant_message': copy.deepcopy(assistant_message),
    }
