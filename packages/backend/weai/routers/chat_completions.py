"""Chat completion, tool-approval resolution, and chat completed routes."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from weai.constants import ERROR_MESSAGES, TASKS
from weai.env import (
    BYPASS_MODEL_ACCESS_CONTROL,
    ENABLE_CUSTOM_MODEL_FALLBACK,
)
from weai.config.webui_chat import BYPASS_ADMIN_ACCESS_CONTROL
from weai.env import ENABLE_ADMIN_CHAT_ACCESS
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.internal.db import get_async_session
from weai.model_routing.tier_service import (
    authorize_model,
    is_tier_group,
    normalize_group_id,
    policy_error,
    virtual_model,
)
from weai.models.chats.schemas import ChatForm
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.models.models import Models
from weai.socket.emitter import get_event_emitter
from weai.socket.sessions import get_user_id_from_session_pool
from weai.tasks import cleanup_task, create_task, has_active_tasks
from weai.utils.access_control import has_permission
from weai.utils.access_control.folders import has_folder_write_access
from weai.utils.auth import get_verified_user
from weai.utils.chat import (
    chat_completed as chat_completed_handler,
)
from weai.utils.chat import (
    generate_chat_completion as chat_completion_handler,
)
from weai.utils.chat import (
    register_temporary_chat_session,
)
from weai.utils.chat_id import is_saved_chat_id, is_temporary_chat_id
from weai.utils.chat_runtime.background_tasks import background_tasks_handler
from weai.utils.chat_runtime.payload_pipeline import process_chat_payload
from weai.utils.chat_runtime.response_context import build_chat_response_context
from weai.utils.chat_runtime.response_finalizer import process_chat_response, publish_chat_failed_event
from weai.utils.chat_variables import normalize_chat_variables
from weai.utils.json_codec import JSONCodec
from weai.utils.text_utils import get_response_error_detail
from weai.utils.dict_utils import merge_model_params
from weai.utils.models import check_model_access, get_all_models
from weai.utils.payload import apply_model_controls
from weai.utils.tool_approval import (
    ResolveToolCallForm,
    build_tool_approval_resume_payload,
    resolve_tool_call_output,
)

log = logging.getLogger(__name__)

router = APIRouter()


async def emit_chat_list_event(metadata: dict, chat_id: str) -> None:
    if not is_saved_chat_id(chat_id):
        return

    event_emitter = await get_event_emitter(metadata, update_db=False)
    if event_emitter:
        folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, metadata.get('user_id'))
        await event_emitter({'type': 'chat:list', 'data': {'chat_id': chat_id, 'folder_id': folder_id}})


async def _set_direct_model(request: Request, model_item: dict, user) -> None:
    if user.role != 'admin':
        raise policy_error('entitlement_missing', 403)
    model_meta = (model_item.get('info') or {}).get('meta') or {}
    knowledge_items = model_meta.get('knowledge')
    if knowledge_items:
        from weai.utils.access_control.files import get_accessible_folder_files

        model_meta['knowledge'] = await get_accessible_folder_files(knowledge_items, user)
    request.state.direct = True
    request.state.model = model_item


async def _resolve_chat_model(request: Request, user, model_id: str | None, model_item: dict):
    await authorize_model(user, model_id)
    if user.role != 'admin' and model_item.get('direct'):
        raise policy_error('entitlement_missing', 403)
    if isinstance(model_id, str) and is_tier_group(model_id):
        return virtual_model(normalize_group_id(model_id)), None, None, False
    model_info = None
    fallback_model = None
    missing_base_model = False
    if not model_item.get('direct', False):
        if model_id not in request.app.state.MODELS:
            raise Exception('Model not found')

        model = request.app.state.MODELS[model_id]
        model_info = await Models.get_model_by_id(model_id)
        missing_base_model = bool(
            model_info and model_info.base_model_id and model_info.base_model_id not in request.app.state.MODELS
        )

        if missing_base_model and ENABLE_CUSTOM_MODEL_FALLBACK:
            fallback_model_id = next(
                (
                    mid.strip()
                    for mid in ((await Config.get('ui.default_models')) or '').split(',')
                    if mid.strip()
                ),
                None,
            )
            if fallback_model_id:
                fallback_model = request.app.state.MODELS.get(fallback_model_id)

        if not BYPASS_MODEL_ACCESS_CONTROL and (user.role != 'admin' or not BYPASS_ADMIN_ACCESS_CONTROL):
            access_model_info = (
                model_info.model_copy(update={'base_model_id': None}) if fallback_model is not None else model_info
            )
            await check_model_access(user, model, model_info=access_model_info)
            if fallback_model is not None:
                await check_model_access(user, fallback_model)
    else:
        model = model_item
        await _set_direct_model(request, model, user)

    return model, model_info, fallback_model, missing_base_model


@router.post('/api/chat/completions')
@router.post('/api/v1/chat/completions')  # Experimental: Compatibility with OpenAI API
async def chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    if user.role == 'admin' and not request.app.state.MODELS:
        await get_all_models(request, user=user)

    model_id = form_data.get('model', None)
    request.state.model_id = model_id
    model_item = form_data.pop('model_item', {})
    if not isinstance(model_item, dict):
        raise HTTPException(400, 'Invalid model item')
    tasks = form_data.pop('background_tasks', None)

    metadata = {}
    try:
        model, model_info, fallback_model, missing_base_model = await _resolve_chat_model(
            request, user, model_id, model_item
        )

        model_capabilities = ((model.get('info') or {}).get('meta') or {}).get('capabilities') or {}

        default_model_params = copy.deepcopy(await Config.get('models.default_params', {}) or {})
        model_info_params = merge_model_params(
            default_model_params,
            model_info.params.model_dump() if model_info and model_info.params else {},
        )
        model_info_params.pop('model_controls', None)
        request_params = {key: value for key, value in (form_data.get('params') or {}).items() if value is not None}
        model_controls = request_params.pop('model_controls', {})
        if not isinstance(model_controls, dict):
            raise HTTPException(400, 'Model control options must be keyed by model.')
        model_controls = {} if form_data.get('automation_id') else model_controls
        if missing_base_model and model_controls.get(model_id):
            raise HTTPException(400, 'Model control options cannot be applied to the fallback model.')
        if model_info_params or request_params:
            form_data['params'] = merge_model_params(model_info_params, request_params)

        if missing_base_model:
            if fallback_model is None:
                raise Exception('Model not found')
            model = fallback_model
            form_data['model'] = fallback_model['id']

        stream_delta_chunk_size = form_data.get('params', {}).get('stream_delta_chunk_size')
        reasoning_tags = form_data.get('params', {}).get('reasoning_tags')
        compact_token_threshold = form_data.get('params', {}).get('compact_token_threshold')

        if model_info_params.get('stream_response') is not None:
            form_data['stream'] = model_info_params.get('stream_response')

        if form_data.get('stream') and model_capabilities.get('usage'):
            form_data['stream_options'] = {**(form_data.get('stream_options') or {}), 'include_usage': True}

        if model_info_params.get('stream_delta_chunk_size'):
            stream_delta_chunk_size = model_info_params.get('stream_delta_chunk_size')

        if model_info_params.get('reasoning_tags') is not None:
            reasoning_tags = model_info_params.get('reasoning_tags')

        if model_info_params.get('compact_token_threshold') is not None:
            compact_token_threshold = model_info_params.get('compact_token_threshold')

        is_new_chat = 'parent_id' in form_data and form_data['parent_id'] is None and not form_data.get('chat_id')
        form_data.pop('parent_id', None)
        form_data.pop('new_chat', None)

        message_ids = form_data.pop('message_ids', None)
        if isinstance(message_ids, list):
            form_data.pop('id', None)
        elif isinstance(message_ids, dict):
            message_ids = [{'model_id': k, 'message_id': v} for k, v in message_ids.items()]
            form_data.pop('id', None)
        else:
            message_ids = [{'model_id': model_id, 'message_id': form_data.pop('id', None)}]

        if user.role != 'admin':
            for entry in message_ids:
                if not isinstance(entry, dict):
                    raise HTTPException(400, 'Invalid message ID')
                await authorize_model(user, entry.get('model_id'))

        user_message = form_data.pop('user_message', None) or form_data.pop('parent_message', None)
        chat_id = form_data.pop('chat_id', None) or ''
        chat_variables = form_data.pop('chat_variables', None)
        existing_chat = await Chats.get_chat_by_id(chat_id) if is_saved_chat_id(chat_id) else None
        if existing_chat and existing_chat.user_id != user.id:
            chat_variables = {}
        elif chat_variables is None:
            chat_variables = existing_chat.variables if existing_chat else {}

        chat_variables = normalize_chat_variables(chat_variables)

        tool_servers = form_data.pop('tool_servers', None)
        if (
            tool_servers
            and user.role != 'admin'
            and not await has_permission(
                user.id,
                'features.direct_tool_servers',
                await Config.get('user.permissions'),
            )
        ):
            tool_servers = None
        if tool_servers and not await Config.get('direct.integrations.enable', False):
            tool_servers = None

        automation_id = form_data.pop('automation_id', None)
        tool_approval_mode = (
            'full'
            if automation_id or chat_id.startswith('channel:')
            else (
                form_data.get('params', {}).get('tool_approval_mode')
                if await Config.get('chat.tool_permissions.enable', False)
                else 'full'
            )
            or 'full'
        )

        approval_resume = getattr(request.state, 'tool_approval_resume', None)
        metadata = {
            'tool_approval_resume': approval_resume[2]
            if approval_resume and approval_resume[:2] == (chat_id, form_data.get('assistant_message_id'))
            else None,
            'user_id': user.id,
            'user_agent': request.headers.get('user-agent', '') or '',
            'internal': getattr(request.state, 'internal', False) is True,
            'chat_id': chat_id,
            'user_message': user_message,
            'user_message_id': user_message.get('id') if user_message else None,
            'assistant_message_id': form_data.pop('assistant_message_id', None),
            'continuation_id': form_data.pop('continuation_id', None),
            'regeneration_message_id': form_data.pop('regeneration_message_id', None),
            'session_id': form_data.pop('session_id', None),
            'automation_id': automation_id,
            'folder_id': form_data.pop('folder_id', None),
            'filter_ids': form_data.pop('filter_ids', []),
            'tool_ids': form_data.get('tool_ids', None),
            'tool_servers': tool_servers,
            'files': form_data.get('files', None),
            'features': form_data.get('features', {}),
            'variables': form_data.get('variables', {}),
            'chat_variables': chat_variables,
            'chat_context': {
                **copy.deepcopy(getattr(request.state, 'chat_context', None) or {}),
                'messages': copy.deepcopy(
                    [message for message in form_data.get('messages', []) if message.get('role') == 'system']
                ),
                'params': {'system': request_params['system']} if 'system' in request_params else {},
                'chat_variables': copy.deepcopy(chat_variables),
            },
            'model': model,
            'direct': model_item.get('direct', False),
            'params': {
                'stream_delta_chunk_size': stream_delta_chunk_size,
                'reasoning_tags': reasoning_tags,
                'compact_token_threshold': compact_token_threshold,
                'function_calling': (
                    form_data.get('params', {}).get('function_calling')
                    or model_info_params.get('function_calling')
                    or 'native'
                ),
                'tool_approval_mode': tool_approval_mode,
                'model_controls': model_controls,
            },
        }

        if is_new_chat:
            metadata['chat_id'] = str(uuid4())

        if is_temporary_chat_id(metadata.get('chat_id')):
            session_id = metadata.get('session_id')
            if not isinstance(session_id, str) or not await register_temporary_chat_session(
                request.app.state.redis,
                metadata['chat_id'],
                user.id,
                session_id,
                get_user_id_from_session_pool(session_id),
                create=True,
            ):
                raise HTTPException(status_code=404, detail='Temporary chat expired or unavailable')

        initial_title_generation = None
        if is_new_chat and tasks and TASKS.TITLE_GENERATION in tasks:
            initial_title_generation = tasks.pop(TASKS.TITLE_GENERATION)

        if metadata.get('chat_id') and user:
            chat_id = metadata['chat_id']

            if is_saved_chat_id(chat_id):
                if is_new_chat:
                    folder_id = metadata['folder_id']
                    if folder_id is not None and not await has_folder_write_access(user.id, folder_id):
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail=ERROR_MESSAGES.NOT_FOUND,
                        )

                    user_message = metadata.get('user_message') or {}
                    user_message_id = user_message.get('id') if user_message else None

                    history_messages = {}
                    all_assistant_ids = [entry['message_id'] for entry in message_ids if entry.get('message_id')]

                    if user_message_id and user_message:
                        user_message['childrenIds'] = all_assistant_ids
                        user_message['user_id'] = user.id
                        user_message['user'] = {'id': user.id, 'name': user.name}
                        history_messages[user_message_id] = user_message

                    for entry in message_ids:
                        target_model_id = entry['model_id']
                        assistant_message_id = entry['message_id']
                        if assistant_message_id:
                            assistant_message = {
                                'id': assistant_message_id,
                                'parentId': user_message_id,
                                'childrenIds': [],
                                'role': 'assistant',
                                'content': '',
                                'done': False,
                                'model': target_model_id,
                                'timestamp': int(time.time()),
                            }
                            if entry.get('modelIdx') is not None:
                                assistant_message['modelIdx'] = entry['modelIdx']
                            history_messages[assistant_message_id] = assistant_message

                    await Chats.insert_new_chat(
                        chat_id,
                        user.id,
                        ChatForm(
                            chat={
                                'id': chat_id,
                                'title': 'New Chat',
                                'models': [entry['model_id'] for entry in message_ids],
                                'history': {
                                    'currentId': all_assistant_ids[0] if all_assistant_ids else user_message_id,
                                    'messages': history_messages,
                                },
                                'messages': [
                                    {'role': 'user', 'content': user_message.get('content', '')},
                                ]
                                if user_message_id
                                else [],
                                'files': metadata.get('files') or [],
                                'tags': [],
                                'timestamp': int(time.time() * 1000),
                            },
                            variables=chat_variables,
                            folder_id=metadata.get('folder_id'),
                        ),
                    )
                    await publish_event(
                        request,
                        EVENTS.CHAT_CREATED,
                        actor=user,
                        subject_id=chat_id,
                        data={'title': 'New Chat'},
                    )
                    await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                    if user_message_id:
                        await publish_event(
                            request,
                            EVENTS.MESSAGE_CREATED,
                            actor=user,
                            subject_id=user_message_id,
                            data={
                                'chat_id': chat_id,
                                'role': 'user',
                                'content_preview': user_message.get('content', '')[:300],
                            },
                        )
                    for entry in message_ids:
                        assistant_message_id = entry.get('message_id')
                        if assistant_message_id:
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=assistant_message_id,
                                data={
                                    'chat_id': chat_id,
                                    'role': 'assistant',
                                    'model': entry.get('model_id'),
                                },
                            )

                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        try:
                            await Chats.insert_chat_files(
                                chat_id,
                                user_message_id,
                                [
                                    file_item.get('id')
                                    for file_item in user_message_files
                                    if file_item.get('type') == 'file'
                                ],
                                user.id,
                            )
                        except Exception as e:
                            log.debug('Error inserting chat files: %s', e)

                    if initial_title_generation is not None and all_assistant_ids:
                        title_metadata = {
                            **metadata,
                            'message_id': all_assistant_ids[0],
                        }
                        event_emitter = await get_event_emitter(title_metadata, update_db=False)
                        title_ctx = {
                            'request': request,
                            'form_data': form_data,
                            'user': user,
                            'metadata': title_metadata,
                            'tasks': {TASKS.TITLE_GENERATION: initial_title_generation},
                            'event_emitter': event_emitter,
                        }

                        async def run_initial_title_generation():
                            try:
                                await background_tasks_handler(title_ctx)
                            except Exception:
                                log.exception('Error generating initial chat title')

                        asyncio.create_task(run_initial_title_generation())
                else:
                    chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
                    if not chat:
                        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)

                    user_message = metadata.get('user_message') or {}
                    assistant_message_id = metadata.get('assistant_message_id')
                    if assistant_message_id:
                        message = await Chats.get_message_by_id_and_message_id(chat_id, assistant_message_id)
                        if not message or (message.get('user_id') or chat.user_id) != user.id:
                            raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
                        if any(entry.get('message_id') != assistant_message_id for entry in message_ids):
                            raise HTTPException(status_code=400, detail='Invalid response ID.')
                        metadata['user_message_id'] = message.get('parentId')
                    else:
                        turn = await Chats.insert_chat_turn(chat_id, user, user_message, message_ids)
                        event_emitter = await get_event_emitter(
                            {**metadata, 'message_id': turn['currentId']}, update_db=False
                        )
                        turn['messages'] = {
                            mid: {key: value for key, value in message.items() if key != 'meta'}
                            for mid, message in turn['messages'].items()
                        }
                        await event_emitter({'type': 'chat:messages', 'data': turn})
                        user_message_id = user_message.get('id')
                        await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                        for message_id, message in turn['messages'].items():
                            if message_id != user_message_id and message.get('parentId') != user_message_id:
                                continue
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=message_id,
                                data={'chat_id': chat_id, 'role': message['role'], 'model': message.get('model')},
                            )
                        if user_message_id and not (
                            getattr(request.state, 'internal', False)
                            or (user_message.get('meta') or {}).get('internal')
                        ):
                            try:
                                from weai.utils.timers import cancel_timers_for_chat

                                await cancel_timers_for_chat(chat_id, 'chat.user_message', user.id)
                            except Exception:
                                log.exception('Failed to cancel chat.user_message timers for chat %s', chat_id)

                    if chat.user_id == user.id:
                        selected_chat_models = user_message.get('models') or [
                            entry['model_id'] for entry in message_ids
                        ]
                        chat_fields = {'models': selected_chat_models}
                        if metadata.get('files') is not None:
                            chat_fields['files'] = metadata['files']
                        await Chats.update_chat_by_id(chat_id, chat_fields, touch=False)
                        await Chats.update_chat_variables_by_id(chat_id, chat_variables)
                    else:
                        tasks = {
                            key: value
                            for key, value in (tasks or {}).items()
                            if key not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                        } or None

                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        await Chats.insert_chat_files(
                            chat_id,
                            user_message.get('id'),
                            [file.get('id') for file in user_message_files if file.get('type') == 'file'],
                            user.id,
                        )

        request.state.metadata = metadata
        form_data['metadata'] = metadata

    except HTTPException:
        raise
    except Exception as e:
        log.warning(f'Error processing chat metadata: {e}')
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    async def process_chat(request, form_data, user, metadata, model, tasks=None):
        error_detail = None
        try:
            try:
                if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                    async with Chats.edit_message_output(metadata['chat_id'], metadata['message_id']) as message:
                        if message is not None:
                            response_meta = dict(message.get('meta') or {})
                            if not metadata.get('assistant_message_id'):
                                response_meta['response_started_at'] = time.time()
                            response_meta.pop('response_ended_at', None)
                            message['meta'] = response_meta
                            message['done'] = False
                if not metadata.get('direct'):
                    target = (
                        model_info
                        if form_data['model'] == model_id
                        else await Models.get_model_by_id(form_data['model'])
                    )
                    controls = target.params.model_dump().get('model_controls', {}) if target else {}
                    form_data['params'] = apply_model_controls(
                        copy.deepcopy(form_data.get('params') or {}),
                        controls,
                        model_controls.get(form_data['model'], {}),
                    )
                ctx = None
                if metadata.get('assistant_message_id') and not is_saved_chat_id(metadata.get('chat_id')):
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, [])
                form_data, metadata, events, paused = await process_chat_payload(
                    request, form_data, user, metadata, model
                )
                if paused:
                    return {'status': True, 'chat_id': metadata.get('chat_id'), 'paused': True}

                if metadata.get('resource_aware_files') and is_saved_chat_id(metadata.get('chat_id')):
                    from weai.documents.document_analysis_tasks import queue_chat_analysis

                    user_content = (metadata.get('user_message') or {}).get('content')
                    if not isinstance(user_content, str):
                        user_content = ''
                    analysis = await queue_chat_analysis(metadata, user, user_content, request, model)
                    if analysis:
                        if 'content' in analysis:
                            await Chats.upsert_message_to_chat_by_id_and_message_id(
                                metadata['chat_id'],
                                metadata['message_id'],
                                {'content': analysis['content'], 'output': [], 'done': True},
                            )
                        emitter = await get_event_emitter(metadata, update_db=False)
                        if emitter and not analysis.get('skip_event'):
                            if metadata.get('agent_turn_id'):
                                from weai.agent_runtime.runtime import AgentRuntime

                                emitter = AgentRuntime.configured().wrap_event_emitter(
                                    metadata['agent_turn_id'],
                                    emitter,
                                    message_id=metadata['message_id'],
                                    run_attempt=metadata.get('agent_turn_attempt', 0),
                                )
                            await emitter({'type': 'chat:document-analysis', 'data': analysis})
                        return {'status': True, 'document_analysis': analysis.get('analysis')}

                if metadata.get('resource_execution_requested'):
                    from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline

                    if not ResourceRequestPipeline.consume_model_call(metadata):
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail='Resource task execution budget is exhausted. Narrow the request and try again.',
                        )

                response = await chat_completion_handler(request, form_data, user)

                if isinstance(response, Response) and response.status_code >= 400:
                    error_detail = get_response_error_detail(response)
                    if metadata.get('session_id') and metadata.get('chat_id'):
                        return None
                    return response

                if ctx is None:
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, events)
                else:
                    ctx.update(form_data=form_data, metadata=metadata, events=events)

                return await process_chat_response(response, ctx)
            except asyncio.CancelledError:
                log.info('Chat processing was cancelled')
                try:

                    async def emit_cancel_event():
                        if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                            async with Chats.edit_message_output(
                                metadata['chat_id'], metadata['message_id']
                            ) as message:
                                if message is not None:
                                    response_meta = dict(message.get('meta') or {})
                                    response_meta.setdefault('response_ended_at', time.time())
                                    message['meta'] = response_meta
                                    message['done'] = True
                        event_emitter = await get_event_emitter(metadata)
                        if event_emitter:
                            await event_emitter({'type': 'chat:tasks:cancel'})

                    await asyncio.shield(emit_cancel_event())
                except Exception:
                    pass
                raise
            except Exception as e:
                error_detail = e.detail if isinstance(e, HTTPException) else str(e)
                log.exception('Exception during process_chat: %s', error_detail)
                if metadata.get('agent_turn_id'):
                    metadata['agent_error'] = {
                        'code': 'chat_processing_failed',
                        'message': str(error_detail)[:2000],
                    }
                if not (metadata.get('session_id') and metadata.get('chat_id')):
                    raise
            finally:
                if error_detail is not None:
                    if metadata.get('agent_turn_id') and not metadata.get('agent_error'):
                        metadata['agent_error'] = {
                            'code': 'chat_response_error',
                            'message': str(error_detail)[:2000],
                        }
                    log.exception('Error processing chat payload: %s', error_detail)
                    if metadata.get('chat_id') and metadata.get('message_id'):
                        if is_saved_chat_id(metadata['chat_id']):
                            try:
                                await Chats.upsert_message_to_chat_by_id_and_message_id(
                                    metadata['chat_id'],
                                    metadata['message_id'],
                                    {
                                        'parentId': metadata.get('user_message_id'),
                                        'error': {'content': error_detail},
                                        'done': True,
                                        'meta': {'response_ended_at': time.time()},
                                    },
                                )
                            except Exception:
                                log.exception('Failed to save chat error')

                        try:
                            event_emitter = await get_event_emitter(metadata)
                            if event_emitter:
                                await event_emitter(
                                    {
                                        'type': 'chat:message:error',
                                        'data': {'error': {'content': error_detail}, 'done': True},
                                    }
                                )
                        except Exception:
                            log.exception('Failed to emit chat error')

                        try:
                            await publish_chat_failed_event(request, user, metadata, str(error_detail))
                        except Exception:
                            log.exception('Failed to publish chat failed event')
        finally:
            try:
                if mcp_clients := metadata.get('mcp_clients'):
                    for client in reversed(list(mcp_clients.values())):
                        try:
                            await client.disconnect()
                        except BaseException as e:
                            log.debug('Error disconnecting MCP client: %s', e)
            except BaseException as e:
                log.debug('Error cleaning up MCP clients: %s', e)

            try:
                chat_id = metadata.get('chat_id')
                task_id = metadata.get('task_id')
                if chat_id and task_id:
                    await cleanup_task(request.app.state.redis, task_id, chat_id)
                    if not await has_active_tasks(request.app.state.redis, chat_id):
                        event_emitter = await get_event_emitter(metadata, update_db=False)
                        if event_emitter:
                            try:
                                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(
                                    chat_id, user.id
                                )
                                await asyncio.shield(
                                    event_emitter(
                                        {
                                            'type': 'chat:active',
                                            'data': {'active': False, 'folder_id': folder_id},
                                        }
                                    )
                                )
                            except asyncio.CancelledError:
                                pass
            except Exception:
                pass

            try:
                chat_id = metadata.get('chat_id')
                if (
                    chat_id
                    and getattr(request.state, 'internal', False) is not True
                    and not await has_active_tasks(request.app.state.redis, chat_id)
                ):
                    from weai.utils.subagents import process_pending_internal_messages

                    await process_pending_internal_messages(
                        request,
                        chat_id,
                        user.id,
                        {
                            'model_id': metadata.get('model_id') or form_data.get('model'),
                            'session_id': metadata.get('session_id'),
                            'tool_ids': metadata.get('tool_ids') or [],
                            'skill_ids': metadata.get('skill_ids') or [],
                            'chat_context': metadata.get('chat_context'),
                            'filter_ids': metadata.get('filter_ids') or [],
                            'terminal_id': metadata.get('terminal_id'),
                            'features': metadata.get('features') or {},
                            'variables': metadata.get('variables') or {},
                        },
                    )
            except Exception:
                log.exception('Failed to process pending internal messages for chat %s', metadata.get('chat_id'))

    if metadata.get('session_id') and metadata.get('chat_id'):
        chat_tasks = {}
        subagent_results = []
        is_internal = getattr(request.state, 'internal', False) is True
        chat_id = metadata['chat_id']

        for idx, entry in enumerate(message_ids):
            target_model_id = entry['model_id']
            assistant_message_id = entry['message_id']
            if not assistant_message_id:
                continue

            if fallback_model is not None and target_model_id == model_id:
                target_model_id = fallback_model['id']

            per_model_metadata = {
                **metadata,
                'chat_context': copy.deepcopy(metadata['chat_context']),
                'message_id': assistant_message_id,
                'task_id': str(uuid4()),
            }

            if is_saved_chat_id(chat_id):
                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    chat_id, assistant_message_id, {'meta': {'task_id': per_model_metadata['task_id']}}, touch=False
                )

            model_form_data = {
                **form_data,
                'model': target_model_id,
                'metadata': per_model_metadata,
            }

            resolved_model = (
                virtual_model(normalize_group_id(target_model_id))
                if is_tier_group(target_model_id)
                else request.app.state.MODELS.get(target_model_id, model)
            )

            model_tasks = (
                tasks
                if idx == 0
                else {
                    k: v for k, v in (tasks or {}).items() if k not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                }
                or None
            )

            async def execute_agent_turn(
                *,
                turn_form_data=model_form_data,
                turn_metadata=per_model_metadata,
                turn_model=resolved_model,
                turn_tasks=model_tasks,
                turn_message_id=assistant_message_id,
                turn_model_id=target_model_id,
            ):
                from weai.agent_runtime.runtime import AgentRuntime

                internal_turn = turn_metadata.get('internal') is True
                runtime_chat_id = None if internal_turn else turn_metadata.get('chat_id')
                agent_runtime = AgentRuntime.configured()
                try:
                    run_result = await agent_runtime.run_chat_turn(
                        owner_id=user.id,
                        chat_id=runtime_chat_id,
                        chat_message_id=turn_message_id,
                        user_message_id=turn_metadata.get('user_message_id'),
                        model_id=turn_model_id,
                        request_payload=turn_form_data,
                        metadata=turn_metadata,
                        parent_session_id=(
                            turn_metadata.get('parent_agent_session_id')
                            or (turn_metadata.get('agent_session_id') if internal_turn else None)
                        ),
                        handler=lambda: process_chat(
                            request, turn_form_data, user, turn_metadata, turn_model, turn_tasks
                        ),
                    )
                    if (
                        turn_metadata.get('resource_pending_wait')
                        and is_saved_chat_id(runtime_chat_id)
                        and turn_message_id
                    ):
                        from weai.documents.resource_wait_watcher import schedule_resource_wait_watcher

                        schedule_resource_wait_watcher(
                            request.app,
                            chat_id=runtime_chat_id,
                            message_id=turn_message_id,
                            owner_id=user.id,
                            session_id=turn_metadata.get('session_id'),
                            pending_wait=turn_metadata['resource_pending_wait'],
                        )
                    return run_result
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    detail = error.detail if isinstance(error, HTTPException) else str(error)
                    message = str(detail)[:2000]
                    error_data = turn_metadata.get('agent_error') or {
                        'code': 'agent_run_start_failed',
                        'message': message,
                    }

                    run_id = turn_metadata.get('agent_turn_id')
                    session_id = turn_metadata.get('agent_session_id')
                    if run_id:
                        try:
                            await agent_runtime._fail_turn(
                                run_id, error_data, run_attempt=turn_metadata.get('agent_turn_attempt')
                            )
                            current = await agent_runtime.repository.get_turn(run_id)
                            if current and session_id:
                                await agent_runtime._update_task_status(
                                    session_id,
                                    user.id,
                                    run_id,
                                    current.status,
                                    run_attempt=turn_metadata.get('agent_turn_attempt'),
                                )
                        except Exception:
                            log.exception('Could not persist terminal state for agent run %s', run_id)

                    if not turn_metadata.get('agent_error'):
                        turn_metadata['agent_error'] = error_data
                        chat_id = turn_metadata.get('chat_id')
                        if is_saved_chat_id(chat_id) and turn_message_id:
                            try:
                                await Chats.upsert_message_to_chat_by_id_and_message_id(
                                    chat_id,
                                    turn_message_id,
                                    {
                                        'parentId': turn_metadata.get('user_message_id'),
                                        'error': {'content': message},
                                        'done': True,
                                        'meta': {'response_ended_at': time.time()},
                                    },
                                )
                            except Exception:
                                log.exception('Could not persist failed assistant message %s', turn_message_id)
                        try:
                            event_emitter = await get_event_emitter(turn_metadata)
                            if event_emitter:
                                await event_emitter(
                                    {
                                        'type': 'chat:message:error',
                                        'data': {'error': {'content': message}, 'done': True},
                                    }
                                )
                        except Exception:
                            log.exception('Could not emit terminal chat error for task %s', turn_metadata.get('task_id'))
                        try:
                            await publish_chat_failed_event(request, user, turn_metadata, message)
                        except Exception:
                            log.exception('Could not publish chat failure for task %s', turn_metadata.get('task_id'))

                    log.exception('Agent run failed after chat request acceptance')
                    return {'status': False, 'chat_id': turn_metadata.get('chat_id'), 'error': error_data}

            process = execute_agent_turn()
            if is_internal:
                subagent_results.append(await process)
                continue

            task_id, task = await create_task(
                request.app.state.redis,
                process,
                id=chat_id,
                task_id=per_model_metadata['task_id'],
            )
            chat_tasks[task_id] = task

        if is_internal:
            return {
                'status': True,
                'task_ids': [],
                'chat_id': chat_id,
                'results': subagent_results,
            }

        if chat_tasks:
            event_emitter = await get_event_emitter(
                {**metadata, 'message_id': message_ids[0]['message_id']},
                update_db=False,
            )
            if event_emitter:
                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, user.id)
                await event_emitter({'type': 'chat:active', 'data': {'active': True, 'folder_id': folder_id}})

        if metadata.get('automation_id') and is_saved_chat_id(chat_id):
            await asyncio.gather(*chat_tasks.values())

        return {
            'status': True,
            'task_ids': list(chat_tasks),
            'chat_id': chat_id,
        }
    else:
        metadata['message_id'] = message_ids[0]['message_id']
        try:
            from weai.agent_runtime.runtime import AgentRuntime

            internal_turn = metadata.get('internal') is True
            result = await AgentRuntime.configured().run_chat_turn(
                owner_id=user.id,
                chat_id=None if internal_turn else metadata.get('chat_id'),
                chat_message_id=metadata.get('message_id'),
                user_message_id=metadata.get('user_message_id'),
                model_id=form_data.get('model'),
                request_payload=form_data,
                metadata=metadata,
                parent_session_id=(
                    metadata.get('parent_agent_session_id')
                    or (metadata.get('agent_session_id') if internal_turn else None)
                ),
                handler=lambda: process_chat(request, form_data, user, metadata, model, tasks),
            )
            if result is None and metadata.get('chat_id') and not internal_turn:
                return {
                    'status': True,
                    'task_ids': [],
                    'chat_id': metadata['chat_id'],
                    'sync_fallback': True,
                }
            return result
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


# Alias for chat_completion (Legacy)
generate_chat_completions = chat_completion
generate_chat_completion = chat_completion


@router.post('/api/v1/chats/{id}/messages/{message_id}/resolve')
async def resolve_chat_message_tool_call(
    request: Request,
    id: str,
    message_id: str,
    form_data: ResolveToolCallForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    resolution = await resolve_tool_call_output(id, message_id, form_data, user, db=db)
    if form_data.action in {'approve', 'reject'}:
        from weai.agent_runtime.runtime import AgentRuntime

        runtime = AgentRuntime.configured()
        session = await runtime.repository.get_session_for_chat(id, owner_id=user.id)
        if session is None:
            raise HTTPException(status_code=409, detail='No durable agent run exists for this approval.')
        turn = await runtime.repository.find_resumable_turn(session.id, message_id)
        call = next(
            (
                item
                for item in resolution.get('output', [])
                if item.get('type') == 'function_call'
                and (item.get('call_id') or item.get('id')) == form_data.call_id
            ),
            None,
        )
        if turn and call:
            raw_arguments = call.get('arguments', {})
            try:
                arguments = JSONCodec.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
            except Exception:
                arguments = None
            if isinstance(arguments, dict):
                await runtime.record_tool_approval(
                    turn.id,
                    owner_id=user.id,
                    call_id=form_data.call_id,
                    tool_name=str(call.get('name') or 'unknown'),
                    arguments=arguments,
                    decision='approved' if form_data.action == 'approve' else 'rejected',
                    approved_by=user.id,
                )
    if resolution['resume'] is None:
        return {'status': True, 'chat_id': id, 'message_id': message_id, 'task_ids': []}
    request.state.tool_approval_resume = (id, message_id, resolution['resume'])
    try:
        payload = await build_tool_approval_resume_payload(id, message_id, chat=resolution['chat'])
        result = await chat_completion(request, payload, user)
    finally:
        del request.state.tool_approval_resume
    return {
        'status': True,
        'chat_id': id,
        'message_id': message_id,
        **(result if isinstance(result, dict) else {}),
    }


async def verify_chat_ownership(chat_id: str | None, user) -> None:
    """Temporary chats are per-socket and unsaved, so they have no owner to check."""
    if not chat_id or is_temporary_chat_id(chat_id):
        return

    if chat_id.startswith('channel:'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Channel chats are not supported on this endpoint',
        )

    if not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS) and not await Chats.is_chat_owner(chat_id, user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


@router.post('/api/chat/completed')
async def chat_completed(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """Deprecated: outlet filters now run inline during chat completion."""
    await verify_chat_ownership(form_data.get('chat_id'), user)

    await authorize_model(user, form_data.get('model'))
    try:
        model_item = form_data.pop('model_item', {})

        if model_item.get('direct', False):
            await _set_direct_model(request, model_item, user)

        return await chat_completed_handler(request, form_data, user)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
