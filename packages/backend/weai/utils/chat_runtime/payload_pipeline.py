"""Chat request payload preparation pipeline, Drive context formatting, and legacy tool/web-search adapters."""

from __future__ import annotations

import copy
import json
import logging
import random
from typing import Any

from fastapi import Request

from weai.config.prompts import CODE_INTERPRETER_PYODIDE_PROMPT, DEFAULT_CODE_INTERPRETER_PROMPT, DEFAULT_VOICE_MODE_PROMPT_TEMPLATE
from weai.env import ENABLE_QUERIES_CACHE, ENABLE_TOOL_SERVERS
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.models.folders import Folders
from weai.models.users import UserModel
from weai.retrieval.web_search_service import SearchForm, process_web_search
from weai.routers.tasks import generate_queries
from weai.socket.emitter import get_event_call, get_event_emitter
from weai.utils.access_control import has_permission
from weai.utils.access_control.files import get_owner_accessible_folder_files
from weai.utils.access_control.folders import has_folder_access
from weai.utils.chat_id import is_saved_chat_id, is_temporary_chat_id
from weai.utils.chat_runtime.citations import apply_source_context_to_messages
from weai.utils.chat_runtime.context_preparation import ContextPreparationAdapters, prepare_chat_context
from weai.utils.chat_runtime.features import ChatFeatureAdapters, process_chat_features
from weai.utils.chat_runtime.file_retrieval import chat_completion_files_handler
from weai.utils.chat_runtime.history import MESSAGE_REPLAY_KEYS, load_messages_from_db
from weai.utils.chat_runtime.image_inputs import convert_url_images_to_base64
from weai.utils.chat_runtime.legacy_tool_calling import LegacyToolCallingAdapters, run_legacy_tool_calling
from weai.utils.chat_runtime.messages import (
    get_reasoning_format,
    normalize_messages_for_model,
    process_messages_with_output,
    sanitize_tool_pairs,
    strip_reasoning_details,
    strip_tool_images,
)
from weai.utils.chat_runtime.resource_context import resolve_chat_resource_context
from weai.utils.chat_runtime.resource_context_preparation import ResourceContextAdapters, prepare_resource_context
from weai.utils.chat_runtime.resource_planning import prepare_resource_execution
from weai.utils.chat_runtime.resource_prompts import build_resource_instructions
from weai.utils.chat_runtime.skill_context import (
    ChatSkillContextAdapters,
    load_chat_skill_services,
    prepare_chat_skill_context,
)
from weai.utils.chat_runtime.tool_loop import resume_tool_calls, store_tool_result_image, terminal_event_handler
from weai.utils.chat_runtime.tool_resolution import ToolResolutionAdapters, resolve_chat_tools
from weai.utils.chat_runtime.web_search import WebSearchAdapters, run_chat_web_search
from weai.utils.context_compaction import apply_summary_checkpoint, compact_messages_for_request
from weai.utils.memory import add_memory_context
from weai.utils.message_tree import (
    add_or_update_system_message,
    add_or_update_user_message,
    get_content_from_message,
    get_last_user_message,
    get_system_message,
    set_last_user_message_content,
)
from weai.utils.text_utils import is_raster_image_content_type
from weai.utils.oauth.sso_manager import get_system_oauth_token
from weai.utils.payload import apply_params_to_form_data, apply_system_prompt_to_body, resolve_system_prompt
from weai.utils.platform_prompt import (
    get_platform_system_prompt,
    prepend_platform_prompt_text,
    prepend_platform_system_prompt,
    sanitize_client_system_messages,
)
from weai.utils.skills import (
    apply_skills_create_prompt,
    extract_skill_ids_from_messages,
    has_prior_user_message,
    strip_skill_mentions,
)
from weai.utils.task import get_task_model_id
from weai.utils.terminals import (
    add_terminal_agents_md,
    filter_user_terminal_tools,
    get_terminal_agents_md,
)
from weai.utils.tool_approval import pending_tool_calls
from weai.utils.tool_search import apply_tool_search
from weai.tools.file_view_tools import display_file
from weai.utils.tools.aggregator import get_tools
from weai.utils.tools.builtin_registry import get_attached_knowledge, get_builtin_tools
from weai.utils.tools.mcp_loader import connect_mcp_server
from weai.utils.tools.schema_compiler import get_builtin_tool_spec
from weai.utils.tools.terminal_servers import get_terminal_tools

log = logging.getLogger(__name__)


async def chat_completion_tools_handler(
    request: Request, body: dict, extra_params: dict, user: UserModel, models: dict, tools: dict
) -> tuple[dict, dict]:
    adapters = LegacyToolCallingAdapters(
        terminal_event_handler=terminal_event_handler,
        store_tool_result_image=store_tool_result_image,
    )
    return await run_legacy_tool_calling(request, body, extra_params, user, models, tools, adapters)


async def chat_web_search_handler(request: Request, form_data: dict, extra_params: dict, user: Any):
    adapters = WebSearchAdapters(
        generate_queries=generate_queries,
        process_web_search=process_web_search,
        search_form_factory=lambda queries: SearchForm(queries=queries),
        queries_cache_enabled=ENABLE_QUERIES_CACHE,
    )
    return await run_chat_web_search(request, form_data, extra_params, user, adapters)


def _resource_aware_file_ids(files):
    from weai.documents.resource_aware import resource_aware_file_ids

    return resource_aware_file_ids(files)


def _has_resource_file_tools(tools):
    from weai.documents.resource_aware import has_resource_file_tools

    return has_resource_file_tools(tools)


async def _read_resource_evidence(owner_id, metadata, query):
    from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline
    from weai.documents.resource_service import search_chat_files

    return await ResourceRequestPipeline(search_chat_files).read(owner_id, metadata, query)


def build_drive_file_context_prompt(files: list[dict] | None) -> str | None:
    """Build a bounded system prompt block listing Google Drive files selected via Picker."""
    if not files:
        return None
    lines: list[str] = []
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or item.get('type') != 'drive_file':
            continue
        file_id = str(item.get('drive_file_id') or item.get('id') or '').strip()
        if not file_id or file_id in seen:
            continue
        seen.add(file_id)
        name = str(item.get('name') or file_id).strip().replace('\n', ' ')[:200]
        mime_type = str(item.get('mime_type') or item.get('content_type') or '').strip().replace('\n', ' ')[:120]
        url = str(item.get('url') or '').strip().replace('\n', ' ')[:300]
        details = [f'file_id={file_id}']
        if mime_type:
            details.append(f'mime_type={mime_type}')
        if url:
            details.append(f'url={url}')
        lines.append(f'- {name} ({", ".join(details)})')
        if len(lines) >= 20:
            break
    if not lines:
        return None
    return (
        '[ATTACHED GOOGLE DRIVE FILES]\n'
        'The user explicitly selected the following Google Drive file(s) via Google Picker and granted '
        'drive.file access to WeAI. Use the connected Google Drive MCP tools with these exact file_id '
        'values to read, inspect, or edit them (mutating operations require user confirmation):\n'
        + '\n'.join(lines)
    )


async def process_chat_payload(request: Request, form_data: dict, user: Any, metadata: dict, model: dict):
    # Ensure chat_id is always a string — external API clients may omit it.
    if not isinstance(metadata.get('chat_id'), str):
        metadata['chat_id'] = ''

    # Arena model resolution — pick the sub-model now so all downstream
    # processing (knowledge, capabilities, tools, params) uses its settings.
    if model.get('owned_by') == 'arena':
        arena_model_ids = model.get('info', {}).get('meta', {}).get('model_ids')
        arena_filter_mode = model.get('info', {}).get('meta', {}).get('filter_mode')
        if arena_model_ids and arena_filter_mode == 'exclude':
            arena_model_ids = [
                available_model['id']
                for available_model in request.app.state.MODELS.values()
                if available_model.get('owned_by') != 'arena' and available_model['id'] not in arena_model_ids
            ]

        if isinstance(arena_model_ids, list) and arena_model_ids:
            selected_model_id = random.choice(arena_model_ids)
        else:
            arena_model_ids = [
                available_model['id']
                for available_model in request.app.state.MODELS.values()
                if available_model.get('owned_by') != 'arena'
            ]
            selected_model_id = random.choice(arena_model_ids)

        selected_model = request.app.state.MODELS.get(selected_model_id)
        if selected_model:
            model = selected_model
            form_data['model'] = selected_model_id
            metadata['selected_model_id'] = selected_model_id

    # Keep the template before apply_params_to_form_data consumes the model parameters.
    model_system_prompt_template = (form_data.get('params') or {}).get('system')

    payload_tools = form_data.get('tools', None)  # snapshot before filters
    form_data = apply_params_to_form_data(form_data, model)
    log.debug(
        'Prepared chat request: model=%s messages=%d',
        form_data.get('model'), len(form_data.get('messages') or []),
    )

    # Guided regeneration: extract before it reaches the LLM provider
    regeneration_prompt = form_data.pop('regeneration_prompt', None)

    chat_id = metadata.get('chat_id')
    user_message_id = metadata.get('user_message_id')
    pending_assistant_message = None
    chat = await Chats.get_chat_by_id(chat_id) if is_saved_chat_id(chat_id) else None
    is_note_chat = bool(chat and (chat.meta or {}).get('internal') is True and (chat.meta or {}).get('type') == 'note')
    use_builtin_tools = is_note_chat or (
        bool(metadata.get('session_id'))
        and metadata.get('params', {}).get('function_calling') != 'legacy'
        and (model.get('info', {}).get('meta', {}).get('capabilities') or {}).get('builtin_tools', True)
    )
    metadata['include_file_context'] = bool(
        chat and chat.user_id == user.id and payload_tools is None and use_builtin_tools
    )

    if is_saved_chat_id(chat_id) and user_message_id:
        db_messages = await load_messages_from_db(chat_id, user_message_id)
        if db_messages:
            assistant_message_id = metadata.get('assistant_message_id')
            if assistant_message_id:
                assistant_message = await Chats.get_message_by_id_and_message_id(chat_id, assistant_message_id)
                checkpoint = ((assistant_message or {}).get('meta') or {}).get('agent_task_state')
                if isinstance(checkpoint, dict) and checkpoint.get('schema_version') == 1:
                    metadata['agent_task_state'] = copy.deepcopy(checkpoint)
                if assistant_message and (assistant_message.get('content') or assistant_message.get('output')):
                    output = assistant_message.get('output') or []
                    if (
                        metadata.get('tool_approval_resume') != 'model'
                        and not assistant_message.get('done', True)
                        and output
                        and output[-1].get('type') == 'message'
                        and output[-1].get('status') == 'in_progress'
                        and any(item.get('type') == 'function_call_output' for item in output)
                        and not pending_tool_calls(output)
                    ):
                        return form_data, metadata, [], True
                    assistant_message = {k: v for k, v in assistant_message.items() if k in MESSAGE_REPLAY_KEYS}
                    db_messages.append(assistant_message)
                    output = assistant_message.get('output')
                    output = output if isinstance(output, list) else []
                    if metadata.get('tool_approval_resume') == 'tools' or pending_tool_calls(output):
                        pending_assistant_message = assistant_message

            regeneration_message_id = metadata.get('regeneration_message_id')
            if regeneration_message_id:
                regenerated_message = await Chats.get_message_by_id_and_message_id(chat_id, regeneration_message_id)
                if regenerated_message and (regenerated_message.get('content') or regenerated_message.get('output')):
                    db_messages.append({k: v for k, v in regenerated_message.items() if k in MESSAGE_REPLAY_KEYS})

            system_message = get_system_message(form_data.get('messages', []))
            form_data['messages'] = [system_message, *db_messages] if system_message else db_messages

            for message in form_data['messages']:
                image_files = [
                    f
                    for f in message.get('files', [])
                    if f.get('type') == 'image' or is_raster_image_content_type(f.get('content_type'))
                ]
                if message.get('role') == 'user' and image_files:
                    text_content = message.get('content', '')
                    if isinstance(text_content, str):
                        message['content'] = [
                            {'type': 'text', 'text': text_content},
                            *[
                                {'type': 'image_url', 'image_url': {'url': f['url']}}
                                for f in image_files
                                if f.get('url')
                            ],
                        ]

    if regeneration_prompt:
        form_data['messages'].append({'role': 'user', 'content': regeneration_prompt})

    allow_system_prompt = (
        user is None
        or getattr(user, 'role', None) == 'admin'
        or await has_permission(user.id, 'chat.system_prompt', await Config.get('user.permissions'))
    )
    form_data['messages'] = sanitize_client_system_messages(
        form_data.get('messages', []),
        allow_system_prompt=allow_system_prompt,
    )

    resource_manifest = []
    if chat and chat.user_id == user.id:
        from weai.documents.resource_service import list_chat_resource_manifest

        resource_manifest = await list_chat_resource_manifest(chat_id, user.id)
    resource_context = resolve_chat_resource_context(
        messages=form_data.get('messages', []),
        request_metadata=metadata,
        request_files=form_data.get('files'),
        resource_manifest=resource_manifest,
        base_include_file_context=metadata['include_file_context'],
        in_project=bool(chat.folder_id if chat and chat.user_id == user.id else metadata.get('folder_id')),
    )
    metadata['resource_chat_has_files'] = resource_context.has_chat_files
    metadata['resource_history_files'] = resource_context.history_files
    metadata['include_file_context'] = resource_context.include_file_context
    metadata['ar_agent_enabled'] = resource_context.agent_enabled

    compaction_messages = None
    context_summary = None
    chat_system_prompt = ''
    if (is_saved_chat_id(chat_id) or is_temporary_chat_id(chat_id)) and user_message_id:
        system_message = get_system_message(form_data.get('messages', []))
        chat_system_prompt = get_content_from_message(system_message) if system_message else ''

        try:
            if (
                pending_assistant_message is not None
                or metadata.get('params', {}).get('function_calling') == 'legacy'
            ):
                form_data['messages'], context_summary, _ = await compact_messages_for_request(
                    request,
                    None,
                    user,
                    form_data.get('messages', []),
                    metadata,
                    form_data['model'],
                    request.app.state.MODELS,
                    chat_system_prompt,
                )
                if context_summary:
                    form_data['messages'] = add_or_update_system_message(
                        f'[CONVERSATION SUMMARY]\n{context_summary}', form_data['messages'], append=True
                    )
            else:
                compaction_messages = form_data.get('messages', [])
                form_data['messages'], context_summary = await apply_summary_checkpoint(compaction_messages)
        except Exception:
            compaction_messages = None
            log.exception('Context compaction failed; continuing with full chat history')

    if pending_assistant_message is not None:
        form_data['messages'] = [
            message for message in form_data['messages'] if message.get('id') != pending_assistant_message.get('id')
        ]

    for message in form_data.get('messages', []):
        output = message.get('output')
        if message.get('role') == 'assistant' and message.get('model') != model['id'] and isinstance(output, list):
            message['output'] = strip_reasoning_details(output)
        if message.get('role') == 'assistant' and isinstance(output, list):
            message['output'] = strip_tool_images(message['output'], model)

    form_data['messages'] = process_messages_with_output(
        form_data.get('messages', []),
        reasoning_format=get_reasoning_format(model),
        include_file_context=metadata['include_file_context'],
    )
    form_data['messages'] = sanitize_tool_pairs(form_data['messages'])
    history_messages = [message for message in form_data['messages'] if message.get('role') != 'system']

    system_message = get_system_message(form_data.get('messages', []))
    if system_message:
        try:
            form_data = await apply_system_prompt_to_body(
                system_message.get('content'), form_data, metadata, user, replace=True
            )
        except Exception:
            pass

    form_data = await convert_url_images_to_base64(form_data, user=user)

    event_emitter = await get_event_emitter(metadata)
    if event_emitter and metadata.get('agent_turn_id'):
        from weai.agent_runtime.runtime import AgentRuntime

        event_emitter = AgentRuntime.configured().wrap_event_emitter(
            str(metadata['agent_turn_id']),
            event_emitter,
            run_attempt=metadata.get('agent_turn_attempt'),
            message_id=metadata.get('message_id'),
        )
    event_caller = await get_event_call(metadata)

    extra_params = {
        '__event_emitter__': event_emitter,
        '__event_call__': event_caller,
        '__user__': user.model_dump() if isinstance(user, UserModel) else {},
        '__metadata__': metadata,
        '__oauth_token__': await get_system_oauth_token(request, user),
        '__request__': request,
        '__model__': model,
        '__chat_id__': metadata.get('chat_id'),
        '__message_id__': metadata.get('message_id'),
    }

    if getattr(request.state, 'direct', False) and hasattr(request.state, 'model'):
        models = {request.state.model['id']: request.state.model}
    else:
        models = request.app.state.MODELS

    from weai.model_routing.tier_service import is_tier_group, normalize_group_id, virtual_model

    if is_tier_group(form_data['model']):
        task_model_id = normalize_group_id(form_data['model'])
        models = {task_model_id: virtual_model(task_model_id)}
    else:
        task_model_id = get_task_model_id(
            form_data['model'],
            await Config.get('task.model.default'),
            await Config.get('task.model.external'),
            models,
        )

    events: list[Any] = []
    sources: list[Any] = []

    chat_id = metadata.get('chat_id', None)
    folder_id = None
    if user and is_saved_chat_id(chat_id):
        folder_id = await Chats.get_chat_folder_id(chat_id, user.id)

    if not folder_id:
        folder_id = metadata.get('folder_id', None)

    if folder_id and user:
        folder = await Folders.get_folder_by_id(folder_id)
        if folder and user.role != 'admin' and not await has_folder_access(user.id, folder, 'read', db=None):
            folder = None

        if folder and folder.data:
            if 'system_prompt' in folder.data:
                form_data = await apply_system_prompt_to_body(folder.data['system_prompt'], form_data, metadata, user)
            if 'files' in folder.data:
                if metadata.get('params', {}).get('function_calling') == 'legacy':
                    form_data['files'] = [
                        {'type': 'folder', 'id': folder.id},
                        *form_data.get('files', []),
                    ]
                else:
                    metadata['folder_knowledge'] = await get_owner_accessible_folder_files(folder)

    user_message = get_last_user_message(form_data['messages'])
    model_knowledge = model.get('info', {}).get('meta', {}).get('knowledge', False)

    if model_knowledge and metadata.get('params', {}).get('function_calling') == 'legacy':
        await event_emitter(
            {
                'type': 'status',
                'data': {
                    'action': 'knowledge_search',
                    'query': user_message,
                    'done': False,
                },
            }
        )

        knowledge_files = []
        for item in model_knowledge:
            if item.get('collection_name'):
                knowledge_files.append(
                    {
                        'id': item.get('collection_name'),
                        'name': item.get('name'),
                        'legacy': True,
                    }
                )
            elif item.get('collection_names'):
                knowledge_files.append(
                    {
                        'name': item.get('name'),
                        'type': 'collection',
                        'collection_names': item.get('collection_names'),
                        'legacy': True,
                    }
                )
            else:
                knowledge_files.append(item)

        files = form_data.get('files', [])
        files.extend(knowledge_files)
        form_data['files'] = files

    form_data.pop('variables', None)

    form_data = await process_chat_features(
        request,
        form_data,
        user,
        model,
        metadata,
        extra_params,
        ChatFeatureAdapters(
            config_get=Config.get,
            has_permission=has_permission,
            add_memory_context=add_memory_context,
            web_search_handler=chat_web_search_handler,
            add_or_update_system_message=add_or_update_system_message,
            add_or_update_user_message=add_or_update_user_message,
            default_voice_prompt=DEFAULT_VOICE_MODE_PROMPT_TEMPLATE,
            default_code_interpreter_prompt=DEFAULT_CODE_INTERPRETER_PROMPT,
            code_interpreter_pyodide_prompt=CODE_INTERPRETER_PYODIDE_PROMPT,
        ),
    )
    features = extra_params['__features__']

    tool_ids = form_data.pop('tool_ids', None)
    terminal_id = form_data.pop('terminal_id', None)
    if not ENABLE_TOOL_SERVERS:
        if terminal_id or metadata.get('tool_servers'):
            log.debug('Excluded external plugins disabled by plugin configuration')
        terminal_id = None
        metadata['tool_servers'] = None
    files = form_data.pop('files', None)
    form_data.pop('folder_id', None)
    metadata['terminal_id'] = terminal_id
    can_author_skills = (
        use_builtin_tools
        and (model.get('info', {}).get('meta', {}).get('builtinTools') or {}).get('skills', True)
        and (
            user.role == 'admin'
            or await has_permission(user.id, 'workspace.skills', await Config.get('user.permissions'))
        )
    )
    skill_authoring_allowed = can_author_skills and has_prior_user_message(form_data.get('messages', []))
    skill_create_denial_reason = 'empty_chat' if can_author_skills else 'disabled'
    if (
        apply_skills_create_prompt(
            form_data.get('messages', []),
            allowed=skill_authoring_allowed,
            denial_reason=skill_create_denial_reason,
        )
        and is_saved_chat_id(chat_id)
        and user_message_id
    ):
        stored_message = await Chats.get_message_by_id_and_message_id(chat_id, user_message_id) or {}
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            chat_id,
            user_message_id,
            {
                'meta': {
                    **(stored_message.get('meta') or {}),
                    'skills_create': {
                        'original_text': get_content_from_message(stored_message),
                        'expanded_text': get_last_user_message(form_data['messages']),
                    },
                }
            },
            touch=False,
        )

    inlet_filter_tools = None if payload_tools is not None else form_data.get('tools', None)

    skill_context = await prepare_chat_skill_context(
        request,
        form_data,
        user,
        model,
        metadata,
        extra_params,
        use_builtin_tools=use_builtin_tools,
        payload_tools=payload_tools,
        terminal_id=terminal_id,
        adapters=ChatSkillContextAdapters(
            config_get=Config.get,
            extract_skill_ids_from_messages=extract_skill_ids_from_messages,
            strip_skill_mentions=strip_skill_mentions,
            add_or_update_system_message=add_or_update_system_message,
            get_last_user_message=get_last_user_message,
            set_last_user_message_content=set_last_user_message_content,
            load_services=load_chat_skill_services,
        ),
    )
    skill_ids = skill_context.skill_ids
    resolved_skill_ids = skill_context.resolved_skill_ids
    model_builtin_tools = skill_context.model_builtin_tools
    prompt = skill_context.prompt

    if files:
        files = list({json.dumps(f, sort_keys=True): f for f in files}.values())
        drive_context_prompt = build_drive_file_context_prompt(files)
        if drive_context_prompt:
            form_data['messages'] = add_or_update_system_message(
                drive_context_prompt, form_data['messages'], append=True
            )

    await prepare_resource_execution(request, metadata, prompt, user, model, Config.get)
    metadata.update(
        {
            'model_id': form_data.get('model'),
            'tool_ids': tool_ids,
            'skill_ids': skill_ids,
            'terminal_id': terminal_id,
            'files': files,
            'features': features,
        }
    )
    form_data['metadata'] = metadata

    tool_resolution = await resolve_chat_tools(
        request,
        form_data,
        user,
        metadata,
        model,
        extra_params,
        sources,
        models=models,
        task_model_id=task_model_id,
        payload_tools=payload_tools,
        inlet_filter_tools=inlet_filter_tools,
        use_builtin_tools=use_builtin_tools,
        model_builtin_tools=model_builtin_tools,
        is_note_chat=is_note_chat,
        features=features,
        resolved_skill_ids=resolved_skill_ids,
        adapters=ToolResolutionAdapters(
            config_get=Config.get,
            connect_mcp_server=connect_mcp_server,
            get_tools=get_tools,
            get_terminal_tools=get_terminal_tools,
            get_terminal_agents_md=get_terminal_agents_md,
            add_terminal_agents_md=add_terminal_agents_md,
            add_or_update_system_message=add_or_update_system_message,
            get_builtin_tool_spec=get_builtin_tool_spec,
            display_file=display_file,
            get_builtin_tools=get_builtin_tools,
            get_attached_knowledge=get_attached_knowledge,
            filter_user_terminal_tools=filter_user_terminal_tools,
            apply_tool_search=apply_tool_search,
            legacy_tool_calling_handler=chat_completion_tools_handler,
            logger=log,
        ),
    )
    form_data = tool_resolution.form_data
    metadata = tool_resolution.metadata
    sources = tool_resolution.sources

    form_data, metadata, sources = await prepare_resource_context(
        request,
        form_data,
        extra_params,
        user,
        model,
        metadata,
        prompt,
        sources,
        ResourceContextAdapters(
            chat_completion_files_handler=chat_completion_files_handler,
            resource_aware_file_ids=_resource_aware_file_ids,
            has_resource_file_tools=_has_resource_file_tools,
            read_resource_evidence=_read_resource_evidence,
        ),
    )

    form_data, metadata, events = await prepare_chat_context(
        request,
        form_data,
        metadata,
        events,
        sources,
        prompt,
        model_system_prompt_template,
        user,
        ContextPreparationAdapters(
            apply_source_context_to_messages=apply_source_context_to_messages,
            build_resource_instructions=build_resource_instructions,
            resolve_system_prompt=resolve_system_prompt,
            get_system_message=get_system_message,
            get_content_from_message=get_content_from_message,
            get_last_user_message=get_last_user_message,
        ),
    )

    if model_knowledge:
        await event_emitter(
            {
                'type': 'status',
                'data': {
                    'action': 'knowledge_search',
                    'query': user_message,
                    'done': True,
                    'hidden': True,
                },
            }
        )

    if pending_assistant_message is not None:
        if await resume_tool_calls(request, form_data, user, model, metadata, pending_assistant_message):
            return form_data, metadata, events, True
        assistant_message = dict(pending_assistant_message)
        if assistant_message.get('model') != model['id'] and isinstance(assistant_message.get('output'), list):
            assistant_message['output'] = strip_reasoning_details(assistant_message['output'])
        if isinstance(assistant_message.get('output'), list):
            assistant_message['output'] = strip_tool_images(assistant_message['output'], model)
        form_data['messages'].extend(
            process_messages_with_output([assistant_message], reasoning_format=get_reasoning_format(model))
        )
        await convert_url_images_to_base64(form_data, user=user)

    form_data = normalize_messages_for_model(form_data)

    if compaction_messages is not None:
        summary_form_data = {**form_data}
        if context_summary:
            summary_form_data['messages'] = add_or_update_system_message(
                f'[CONVERSATION SUMMARY]\n{context_summary}',
                [dict(message) for message in form_data['messages']],
                append=True,
            )
        try:
            _, context_summary, compacted = await compact_messages_for_request(
                request,
                summary_form_data,
                user,
                compaction_messages,
                metadata,
                form_data['model'],
                request.app.state.MODELS,
                chat_system_prompt,
            )
            if compacted:
                compacted_count = len(
                    sanitize_tool_pairs(
                        process_messages_with_output(
                            compacted,
                            reasoning_format=get_reasoning_format(model),
                            include_file_context=metadata['include_file_context'],
                        )
                    )
                )
                compacted_ids = {id(message) for message in history_messages[:compacted_count]}
                form_data['messages'] = [
                    message for message in form_data['messages'] if id(message) not in compacted_ids
                ]
        except Exception:
            log.exception('Context compaction failed; continuing with full chat history')

        if context_summary:
            summary_content = f'[CONVERSATION SUMMARY]\n{context_summary}'
            form_data['messages'] = add_or_update_system_message(summary_content, form_data['messages'], append=True)
            base_system_prompt = metadata['base_system_prompt']
            metadata['base_system_prompt'] = (
                f'{base_system_prompt}\n{summary_content}' if base_system_prompt else summary_content
            )

    platform_prompt = await get_platform_system_prompt(user)
    form_data['messages'] = prepend_platform_system_prompt(form_data.get('messages', []), platform_prompt)
    metadata['base_system_prompt'] = prepend_platform_prompt_text(
        metadata.get('base_system_prompt'), platform_prompt
    )

    return form_data, metadata, events, False
