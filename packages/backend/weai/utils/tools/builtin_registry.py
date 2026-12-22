from __future__ import annotations

import asyncio
import logging

from fastapi import Request

from weai.env import ENABLE_TOOLS
from weai.models.config import Config
from weai.tools.chat_resources import search_chats, view_chat
from weai.tools.code_tools import execute_code
from weai.tools.document_resources import grep_chat_files, list_chat_files, query_chat_files
from weai.tools.file_view_tools import display_file, render_a2ui, view_file, view_knowledge_file
from weai.tools.image_tools import generate_image
from weai.tools.interaction_tools import ask_user, read_agent_artifact
from weai.tools.knowledge_fs import kb_exec
from weai.tools.knowledge_tools import (
    grep_knowledge_files,
    list_knowledge,
    list_knowledge_bases,
    query_knowledge_bases,
    query_knowledge_files,
    search_knowledge_bases,
    search_knowledge_files,
)
from weai.tools.memory_resources import (
    add_memory,
    delete_memory,
    list_memories,
    list_memory_paths,
    read_memory_path,
    replace_memory_content,
    search_memories,
    update_memory,
)
from weai.tools.skill_authoring_tools import (
    create_skill,
    create_tool,
    grep_skill_files,
    read_skill_file,
    update_skill_files,
    view_skill,
)
from weai.tools.task_tools import create_tasks, update_task
from weai.tools.time_resources import calculate_timestamp, get_current_timestamp
from weai.tools.web_tools import fetch_url, search_web
from weai.utils.access_control import has_permission
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.document_image_consent import is_office_document_context
from weai.utils.tools.schema_compiler import (
    get_async_tool_function_and_apply_extra_params,
    get_builtin_function_introspection,
    get_builtin_tool_spec,
)
from weai.utils.voice_avatar import avatar_animation_tools

log = logging.getLogger(__name__)


def get_attached_knowledge(model: dict, metadata: dict) -> list[dict]:
    model_meta = model.get('info', {}).get('meta', {})
    knowledge = []
    seen = set()

    for source, items in (
        ('model', model_meta.get('knowledge') or []),
        ('folder', metadata.get('folder_knowledge') or []),
    ):
        for item in items:
            if not isinstance(item, dict):
                continue
            key = (item.get('type'), item.get('id'))
            if not all(key) or key in seen:
                continue
            knowledge.append({**item, 'source': source})
            seen.add(key)

    file_context_enabled = (model_meta.get('capabilities') or {}).get('file_context', True)
    if not file_context_enabled:
        for item in metadata.get('files') or []:
            if not isinstance(item, dict) or item.get('type') not in ('collection', 'note'):
                continue
            key = (item.get('type'), item.get('id'))
            if not all(key) or key in seen:
                continue
            knowledge.append(
                {
                    'type': item.get('type'),
                    'id': item.get('id'),
                    'name': item.get('name'),
                    'source': 'chat',
                }
            )
            seen.add(key)

    return knowledge


async def get_builtin_tools(
    request: Request, extra_params: dict, features: dict = None, model: dict = None, is_note_chat: bool = False
) -> dict[str, dict]:
    """
    Get built-in tools for native function calling.
    Only returns tools when BOTH the global config is enabled AND the model capability allows it.
    """
    tools_dict = {}
    builtin_functions = []
    features = features or {}
    model = model or {}

    # Helper to get model capabilities (defaults to True if not specified)
    def get_model_capability(name: str, default: bool = True) -> bool:
        return (model.get('info', {}).get('meta', {}).get('capabilities') or {}).get(name, default)

    # Helper to check if a builtin tool category is enabled via meta.builtinTools
    # Defaults to True if not specified (backward compatible)
    def is_builtin_tool_enabled(category: str, default: bool = True) -> bool:
        builtin_tools = model.get('info', {}).get('meta', {}).get('builtinTools', {})
        return builtin_tools.get(category, default)

    # Helper to check user-level feature permission (admins always pass)
    user = extra_params.get('__user__', {})
    config = await Config.get_many(
        'memories.enable',
        'web.search.enable',
        'image_generation.enable',
        'code_interpreter.enable',
        'notes.enable',
        'channels.enable',
        'automations.enable',
        'calendar.enable',
        'ui.enable_user_webhooks',
        'subagents.enable',
        'subagents.background_enabled',
    )

    async def has_user_permission(feature_key: str) -> bool:
        if user.get('role') == 'admin':
            return True
        return await has_permission(
            user.get('id', ''),
            f'features.{feature_key}',
            await Config.get('user.permissions'),
        )

    async def has_user_chat_permission(permission_key: str) -> bool:
        if user.get('role') == 'admin':
            return True
        return await has_permission(
            user.get('id', ''),
            f'chat.{permission_key}',
            await Config.get('user.permissions'),
        )

    gestures = (model.get('info', {}).get('meta', {}).get('voice_avatar') or {}).get('gestures', [])
    event_call = extra_params.get('__event_call__')
    if (
        features.get('voice')
        and gestures
        and event_call
        and get_model_capability('builtin_tools')
        and not getattr(request.state, 'internal', False)
        and await has_user_chat_permission('call')
    ):
        spec = avatar_animation_tools(gestures)[0]
        spec.pop('type')
        names = set(spec['parameters']['properties']['name']['enum'])

        async def play_animation(name: str):
            if not isinstance(name, str) or name not in names:
                return {'status': 'unavailable'}
            try:
                result = await asyncio.wait_for(
                    event_call({'type': 'voice:play_animation', 'data': {'name': name, 'model_id': model['id']}}),
                    timeout=3,
                )
                if isinstance(result, dict) and result.get('status') in {'started', 'cancelled', 'unavailable'}:
                    return {'status': result['status']}
            except Exception:
                pass
            return {'status': 'unavailable'}

        tools_dict['play_animation'] = {
            'tool_id': 'builtin:play_animation',
            'callable': play_animation,
            'spec': spec,
            'type': 'builtin',
        }

    # Time utilities - available for date calculations
    if is_builtin_tool_enabled('time'):
        builtin_functions.extend([get_current_timestamp, calculate_timestamp])

    if is_builtin_tool_enabled('user_input', True):
        builtin_functions.append(ask_user)

    if is_builtin_tool_enabled('a2ui', True) and get_model_capability('builtin_tools'):
        builtin_functions.append(render_a2ui)

    metadata = extra_params.get('__metadata__') or {}
    chat_files = metadata.get(
        'resource_files', metadata.get('files') or extra_params.get('__files__') or []
    )
    has_chat_files = any(
        isinstance(item, dict)
        and item.get('type', 'file') == 'file'
        and (item.get('id') or item.get('url'))
        and not str(item.get('id') or item.get('url')).startswith(('http://', 'https://', 'data:'))
        for item in chat_files
    )

    if (
        is_builtin_tool_enabled('files')
        and (metadata.get('resource_aware_files') or get_model_capability('file_upload'))
        and (metadata.get('resource_aware_files') or not get_model_capability('file_context'))
        and (not metadata.get('resource_aware_files') or metadata.get('resource_model_tools'))
        and not metadata.get('resource_greeting')
        and (has_chat_files or (metadata.get('resource_aware_files') and metadata.get('resource_chat_has_files')))
        and await has_user_chat_permission('file_upload')
    ):
        if metadata.get('resource_aware_files'):
            # query_chat_files may return a full document in slim mode.
            builtin_functions.extend([list_chat_files, grep_chat_files, view_file, display_file])
            # Resource API readers are request-scoped adapters over the same chat ACL.
            # Expose them here even when the model's global Agent Runtime category is off.
            from weai.agent_runtime.tools.document_read import (
                list_editable_documents,
                read_editable_document,
                search_editable_document,
            )
            from weai.agent_runtime.tools.document_tasks import (
                cancel_document_task,
                get_document_task,
                resume_document_task,
                start_document_summary_task,
            )

            existing_names = {func.__name__ for func in builtin_functions}
            builtin_functions.extend(
                func
                for func in (
                    list_editable_documents,
                    read_editable_document,
                    search_editable_document,
                    start_document_summary_task,
                    get_document_task,
                    cancel_document_task,
                    resume_document_task,
                )
                if func.__name__ not in existing_names
            )
        else:
            builtin_functions.extend([list_chat_files, query_chat_files, grep_chat_files, view_file, display_file])

    # Knowledge base tools - conditional injection based on model knowledge
    # If model has attached knowledge (any type), only provide query_knowledge_files
    # Otherwise, provide all KB browsing tools
    model_knowledge = get_attached_knowledge(model, metadata)
    if is_builtin_tool_enabled('knowledge'):
        from weai.env import ENABLE_KB_EXEC

        if ENABLE_KB_EXEC:
            builtin_functions.append(kb_exec)
            builtin_functions.append(query_knowledge_files)
            builtin_functions.append(display_file)
            if not model_knowledge:
                builtin_functions.append(query_knowledge_bases)
                builtin_functions.append(search_knowledge_bases)
        elif model_knowledge:
            builtin_functions.extend(
                [list_knowledge, search_knowledge_files, grep_knowledge_files, query_knowledge_files]
            )

            knowledge_types = {item.get('type') for item in model_knowledge}
            if 'file' in knowledge_types or 'collection' in knowledge_types:
                builtin_functions.extend([view_file, view_knowledge_file, display_file])
        else:
            builtin_functions.extend(
                [
                    list_knowledge_bases,
                    search_knowledge_bases,
                    query_knowledge_bases,
                    grep_knowledge_files,
                    search_knowledge_files,
                    query_knowledge_files,
                    view_knowledge_file,
                    display_file,
                ]
            )

    # Chats tools - search and fetch user's chat history
    if is_builtin_tool_enabled('chats'):
        builtin_functions.extend([search_chats, view_chat])

    # Add memory tools when memory is enabled and the model allows this builtin category.
    if (
        is_builtin_tool_enabled('memory')
        and config.get('memories.enable')
        and features.get('memory')
        and get_model_capability('memory')
        and await has_user_permission('memories')
    ):
        builtin_functions.extend(
            [
                search_memories,
                list_memory_paths,
                read_memory_path,
                list_memories,
                update_memory,
                add_memory,
                replace_memory_content,
                delete_memory,
            ]
        )

    # Add web search tools if builtin category enabled AND enabled globally AND model has web_search capability
    if (
        is_builtin_tool_enabled('web_search')
        and config.get('web.search.enable')
        and get_model_capability('web_search')
        and features.get('web_search')
        and await has_user_permission('web_search')
    ):
        builtin_functions.extend([search_web, fetch_url])

    # Add image generation/edit tools if builtin category enabled,
    # globally enabled, and allowed by model capability.
    if (
        is_builtin_tool_enabled('image_generation')
        and config.get('image_generation.enable')
        and get_model_capability('image_generation')
        and await has_user_permission('image_generation')
        and is_office_document_context(metadata)
    ):
        builtin_functions.append(generate_image)

    # Add code interpreter tool if builtin category enabled,
    # globally enabled, and allowed by model capability.
    if (
        is_builtin_tool_enabled('code_interpreter')
        and config.get('code_interpreter.enable')
        and get_model_capability('code_interpreter')
        and features.get('code_interpreter')
        and await has_user_permission('code_interpreter')
    ):
        builtin_functions.append(execute_code)

    # Skills tools - overview, targeted search, and bounded reads of relevant passages.
    skill_ids = sorted(set(extra_params.get('__skill_ids__') or []))
    workspace_skill_ids = [skill_id for skill_id in skill_ids if not skill_id.startswith('terminal:')]
    if is_builtin_tool_enabled('skills'):
        if skill_ids:
            builtin_functions.extend([view_skill, read_skill_file, grep_skill_files])
        if workspace_skill_ids:
            builtin_functions.append(update_skill_files)
        if user.get('role') == 'admin' or await has_permission(
            user.get('id', ''), 'workspace.skills', await Config.get('user.permissions')
        ):
            builtin_functions.append(create_skill)

    if ENABLE_TOOLS and is_builtin_tool_enabled('tools'):
        if user.get('role') == 'admin' or await has_permission(
            user.get('id', ''), 'workspace.tools', await Config.get('user.permissions')
        ):
            builtin_functions.append(create_tool)

    # Task management - break down complex work into trackable steps
    # Task state is stored on the chats row; local/channel IDs do not have one.
    if is_builtin_tool_enabled('tasks') and is_saved_chat_id(metadata.get('chat_id')):
        builtin_functions.extend([create_tasks, update_task])

    if (
        is_builtin_tool_enabled('agent_runtime_documents')
        and extra_params.get('__metadata__', {}).get('ar_agent_enabled')
        and not (
            extra_params.get('__metadata__', {}).get('resource_aware_files')
            and extra_params.get('__metadata__', {}).get('resource_greeting')
        )
    ):
        from weai.agent_runtime.agent_tools import get_agent_tools

        builtin_functions.extend(get_agent_tools())

    # Hidden per-user Outline Brain tools: available automatically across normal chats
    # and agent turns whenever server-side Outline env vars are configured.
    if is_builtin_tool_enabled('outline_brain') and not metadata.get('resource_greeting'):
        from weai.integrations.outline_brain import get_outline_brain_tools

        existing_names = {func.__name__ for func in builtin_functions}
        builtin_functions.extend(
            func for func in get_outline_brain_tools() if func.__name__ not in existing_names
        )

    if getattr(request.state, 'internal', False) is True:
        from weai.utils.subagents import MUTATING_MEMORY_TOOLS

        builtin_functions = [func for func in builtin_functions if func.__name__ not in MUTATING_MEMORY_TOOLS]

    # Truncated output references must remain readable in the same durable turn.
    # This is read-only and enforces the current user's artifact ownership.
    if builtin_functions and get_model_capability('builtin_tools'):
        builtin_functions.append(read_agent_artifact)

    for func in builtin_functions:
        callable = await get_async_tool_function_and_apply_extra_params(
            func,
            {
                '__request__': request,
                '__user__': extra_params.get('__user__', {}),
                '__event_emitter__': extra_params.get('__event_emitter__'),
                '__event_call__': extra_params.get('__event_call__'),
                '__metadata__': extra_params.get('__metadata__'),
                '__files__': chat_files,
                '__chat_id__': extra_params.get('__chat_id__'),
                '__message_id__': extra_params.get('__message_id__'),
                '__model__': model,
                '__model_knowledge__': model_knowledge,
            },
            get_builtin_function_introspection(func),
        )

        spec = get_builtin_tool_spec(func)
        tools_dict[func.__name__] = {
            'tool_id': f'builtin:{func.__name__}',
            'callable': callable,
            'spec': spec,
            'type': 'builtin',
        }

    return tools_dict
