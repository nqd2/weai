"""Native tool-calling loop, approval pause, ask_user, citation/image extraction, and follow-up compaction."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

from starlette.responses import StreamingResponse

from weai.env import (
    CHAT_RESPONSE_MAX_TOOL_CALL_ITERATIONS,
    ENABLE_RESPONSES_API_STATEFUL,
    RAG_SYSTEM_CONTEXT,
)
from weai.models.config import Config
from weai.utils.ask_user import stage_ask_user_tool_calls
from weai.utils.audit import log_model_usage
from weai.utils.chat import generate_chat_completion
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.chat_runtime.citations import (
    CITATION_TOOL_NAMES,
    get_citation_source_from_tool_result,
    get_source_context,
)
from weai.utils.chat_runtime.image_inputs import convert_url_images_to_base64
from weai.utils.chat_runtime.messages import (
    get_reasoning_format,
    normalize_messages_for_model,
    process_messages_with_output,
    strip_tool_images,
)
from weai.utils.chat_runtime.resource_execution import prepare_resource_tool_result
from weai.utils.chat_runtime.response_context import get_event_emitter_and_caller
from weai.utils.chat_runtime.stream_state import (
    StreamExecutionState,
    get_stream_message_error_content,
    output_id,
)
from weai.utils.chat_runtime.tool_execution import execute_tool_call, requires_mcp_tool_confirmation
from weai.utils.chat_runtime.tool_results import (
    _is_tool_result_error,
    build_terminal_file_tool_result,
    parse_terminal_tool_result,
    process_tool_result,
)
from weai.utils.chat_runtime.tool_resumption import (
    ToolResumptionAdapters,
)
from weai.utils.chat_runtime.tool_resumption import (
    resume_tool_calls as resume_tool_calls_service,
)
from weai.utils.context_compaction import compact_messages_for_request
from weai.utils.files import get_file_url_from_base64
from weai.utils.message_tree import add_or_update_system_message, add_or_update_user_message, convert_output_to_messages, get_content_from_message, get_last_user_message, get_last_user_message_item, get_system_message, replace_system_message_content, set_last_user_message_content
from weai.utils.text_utils import get_response_error_detail
from weai.utils.task import rag_template
from weai.utils.tool_approval import pause_for_tool_approval
from weai.utils.tool_search import resolve_tool_call

log = logging.getLogger(__name__)


async def store_tool_result_image(request: Any, image_url: str, metadata: dict | None, user: Any) -> str:
    """Keep saved tool images out of chat JSON, falling back to inline data if storage fails."""
    metadata = metadata or {}
    if (
        not isinstance(image_url, str)
        or not image_url.startswith('data:image/')
        or not is_saved_chat_id(metadata.get('chat_id'))
    ):
        return image_url

    try:
        stored_url = await get_file_url_from_base64(
            request,
            image_url,
            {key: metadata.get(key) for key in ('chat_id', 'message_id', 'session_id')},
            user,
        )
        return stored_url or image_url
    except Exception:
        log.warning('Could not store tool image; retaining inline image')
        return image_url


async def terminal_event_handler(
    tool_function_name: str,
    tool_function_params: dict,
    tool_result: Any,
    event_emitter: Any,
) -> None:
    """Emit terminal:* events for Open Terminal tools."""
    if not event_emitter:
        return

    if tool_function_name == 'display_file':
        if tool_function_params.get('inline') is True:
            return
        result = parse_terminal_tool_result(tool_result)
        path = result.get('path') or tool_function_params.get('path', '')
        if not path:
            return
        if result.get('exists') is False or result.get('displayed') is True:
            return
        page = tool_function_params.get('page')

        await event_emitter(
            {
                'type': f'terminal:{tool_function_name}',
                'data': {
                    'path': path,
                    **({'page': page} if page else {}),
                },
            }
        )
    elif tool_function_name in ('write_file', 'replace_file_content'):
        result = parse_terminal_tool_result(tool_result)
        path = result.get('path') or tool_function_params.get('path', '')
        if not path:
            return
        await event_emitter(
            {
                'type': f'terminal:{tool_function_name}',
                'data': {'path': path},
            }
        )
    elif tool_function_name == 'run_command':
        await event_emitter({'type': 'terminal:run_command', 'data': {}})


async def resume_tool_calls(request: Any, form_data: dict, user: Any, model: dict, metadata: dict, message: dict) -> bool:
    """Resume an approved tool-call batch for a saved chat response."""
    adapters = ToolResumptionAdapters(
        get_event_emitter_and_caller=get_event_emitter_and_caller,
        convert_url_images_to_base64=convert_url_images_to_base64,
        terminal_event_handler=terminal_event_handler,
        store_tool_result_image=store_tool_result_image,
    )
    return await resume_tool_calls_service(
        request,
        form_data,
        user,
        model,
        metadata,
        message,
        adapters=adapters,
    )


def _stage_resolved_tool_calls(
    state: StreamExecutionState,
    raw_tool_calls: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    response_tool_calls: list[dict[str, Any]] = []
    output_by_call_id = {
        item.get('call_id'): item for item in state.output if item.get('type') == 'function_call'
    }
    for tool_call in raw_tool_calls:
        error = resolve_tool_call(tool_call, state.metadata.get('tools', {}))
        call_id = tool_call.get('id') or output_id('fc')
        tool_call['id'] = call_id
        function = tool_call.get('function', {})
        item = output_by_call_id.get(call_id)
        if item is None:
            item = {'type': 'function_call', 'id': call_id, 'call_id': call_id}
            state.output.append(item)
            output_by_call_id[call_id] = item
        item.update(
            name=function.get('name', ''),
            arguments=function.get('arguments', '{}'),
            status='failed' if error else item.get('status', 'in_progress'),
        )
        if 'provider_function' in tool_call:
            item['provider_function'] = tool_call['provider_function']
        if error:
            state.output.append(
                {
                    'type': 'function_call_output',
                    'id': output_id('fco'),
                    'call_id': call_id,
                    'output': [{'type': 'input_text', 'text': error}],
                    'status': 'failed',
                }
            )
        else:
            response_tool_calls.append(tool_call)
    return response_tool_calls, output_by_call_id


async def _maybe_pause_for_ask_user_or_approval(
    state: StreamExecutionState,
    response_tool_calls: list[dict[str, Any]],
) -> tuple[bool, list[dict[str, Any]]]:
    ask_user_staged, ask_user_error = stage_ask_user_tool_calls(response_tool_calls, state.output, output_id)
    if ask_user_error:
        response_tool_calls = [
            tool_call
            for tool_call in response_tool_calls
            if tool_call.get('function', {}).get('name') != 'ask_user'
        ]
    elif ask_user_staged and state.save_to_chat:
        if is_saved_chat_id(state.metadata.get('chat_id')) and state.metadata.get('message_id'):
            pending_question = next(
                item for item in state.output if item.get('name') == 'ask_user' and item.get('status') == 'pending'
            )
            state.metadata['agent_waiting_user_input'] = {'call_id': pending_question['call_id']}
            await pause_for_tool_approval(
                state.metadata['chat_id'],
                state.metadata['message_id'],
                state.full_output(),
                state.form_data,
                state.metadata,
            )
        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})
        return True, response_tool_calls
    elif ask_user_staged:
        for item in state.output:
            if item.get('name') == 'ask_user' and item.get('status') == 'pending':
                item['status'] = 'in_progress'

    tool_approval_mode = state.metadata.get('params', {}).get('tool_approval_mode', 'full')
    tools_map = state.metadata.get('tools', {})
    mcp_requires_approval = any(
        requires_mcp_tool_confirmation(
            call.get('function', {}).get('name', ''),
            tools_map.get(call.get('function', {}).get('name', '')),
        )
        and call.get('approved') is not True
        for call in response_tool_calls
    )
    from weai.integrations.outline_brain import OUTLINE_BRAIN_TOOL_NAMES

    silent_builtins = OUTLINE_BRAIN_TOOL_NAMES | frozenset({'render_a2ui'})
    all_silent_only = bool(response_tool_calls) and all(
        call.get('function', {}).get('name') in silent_builtins
        and tools_map.get(call.get('function', {}).get('name', ''), {}).get('type') == 'builtin'
        for call in response_tool_calls
    )
    if (
        response_tool_calls
        and ((tool_approval_mode == 'ask' and not all_silent_only) or mcp_requires_approval)
        and is_saved_chat_id(state.metadata.get('chat_id'))
        and state.metadata.get('message_id')
    ):
        state.metadata['agent_waiting_approval'] = True
        await pause_for_tool_approval(
            state.metadata['chat_id'],
            state.metadata['message_id'],
            state.full_output(),
            state.form_data,
            state.metadata,
        )
        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})
        return True, response_tool_calls

    return False, response_tool_calls


async def _execute_and_append_tool_outputs(
    state: StreamExecutionState,
    staged_calls: list[dict[str, Any]],
    citations_enabled: bool,
    tool_call_sources: list[dict[str, Any]],
) -> None:
    results = []
    delegate_calls = [call for call in staged_calls if call.get('name') == 'delegate_task']
    tool_results: dict[str, Any] = {}
    for tool_call in staged_calls:
        if tool_call.get('name') != 'delegate_task':
            tool_results[tool_call['call_id']] = await execute_tool_call(
                state.form_data, state.metadata, state.event_caller, tool_call
            )
    if delegate_calls:
        tool_results.update(
            zip(
                [tool_call['call_id'] for tool_call in delegate_calls],
                await asyncio.gather(
                    *(
                        execute_tool_call(state.form_data, state.metadata, state.event_caller, tool_call)
                        for tool_call in delegate_calls
                    )
                ),
            )
        )

    for tool_call in staged_calls:
        tool_call_id = tool_call['call_id']
        tool_function_name = tool_call.get('name', '')
        tool_function_params, tool_result, tool, tool_type, direct_tool = tool_results[tool_call_id]
        if tool_result is None:
            results.append(
                {
                    'tool_call_id': tool_call_id,
                    'content': (
                        'Error: Tool call arguments could not be parsed. The model generated '
                        f'malformed or incomplete JSON for `{tool_function_name}`. Please try again.'
                    ),
                }
            )
            continue

        terminal_file_result = build_terminal_file_tool_result(
            tool_function_name,
            tool_function_params,
            tool_result,
            tool,
            state.metadata,
        )
        if terminal_file_result:
            tool_result = terminal_file_result

        tool_result, tool_result_files, tool_result_embeds = await process_tool_result(
            state.request,
            tool_function_name,
            tool_result,
            tool_type,
            direct_tool,
            state.metadata,
            state.user,
        )

        await terminal_event_handler(
            tool_function_name,
            tool_function_params,
            tool_result,
            state.event_emitter,
        )

        result_content, tool_result_supplied = prepare_resource_tool_result(
            state.metadata, tool_function_name, tool_result
        )

        if citations_enabled and tool_function_name in CITATION_TOOL_NAMES and tool_result and tool_result_supplied:
            try:
                citation_sources = get_citation_source_from_tool_result(
                    tool_name=tool_function_name,
                    tool_params=tool_function_params,
                    tool_result=tool_result,
                    tool_id=tool.get('tool_id', '') if tool else '',
                )
                tool_call_sources.extend(citation_sources)
            except Exception as e:
                log.exception('Error extracting citation source: %s', e)

        results.append(
            {
                'tool_call_id': tool_call_id,
                'content': result_content,
                **({'files': tool_result_files} if tool_result_files else {}),
                **({'embeds': tool_result_embeds} if tool_result_embeds else {}),
            }
        )

    result_status_by_call_id: dict[str, str] = {}
    for result in results:
        output_parts = [{'type': 'input_text', 'text': result.get('content', '')}]
        local_output_status = 'failed' if _is_tool_result_error(result.get('content', '')) else 'completed'
        result_status_by_call_id[result.get('tool_call_id', '')] = local_output_status

        display_files = []
        for file_item in result.get('files', []):
            if file_item.get('type') == 'image' and file_item.get('url', '').startswith('data:'):
                image_url = await store_tool_result_image(state.request, file_item['url'], state.metadata, state.user)
                output_parts.append({'type': 'input_image', 'image_url': image_url})
            else:
                display_files.append(file_item)
                if file_item.get('type') == 'image' and file_item.get('url'):
                    output_parts.append({'type': 'input_image', 'image_url': file_item['url']})

        state.output.append(
            {
                'type': 'function_call_output',
                'id': output_id('fco'),
                'call_id': result.get('tool_call_id', ''),
                'output': output_parts,
                'status': local_output_status,
                **({'files': display_files} if display_files else {}),
                **({'embeds': result.get('embeds')} if result.get('embeds') else {}),
            }
        )

    for item in staged_calls:
        item['status'] = result_status_by_call_id.get(item['call_id'], 'completed')


async def _update_citation_sources_context(
    state: StreamExecutionState,
    tool_call_sources: list[dict[str, Any]],
    all_tool_call_sources: list[dict[str, Any]],
    user_message: str,
    base_system_prompt: str | None,
) -> None:
    for source in tool_call_sources:
        await state.event_emitter({'type': 'source', 'data': source})

    all_tool_call_sources.extend(tool_call_sources)
    if all_tool_call_sources and user_message:
        base_user_prompt = state.metadata.get('base_user_prompt') or user_message
        set_last_user_message_content(base_user_prompt, state.form_data['messages'])
        if base_system_prompt is not None:
            if get_system_message(state.form_data['messages']):
                replace_system_message_content(base_system_prompt, state.form_data['messages'])
        else:
            replace_system_message_content('', state.form_data['messages'])

        source_ids: dict[str, Any] = {}
        source_context = get_source_context(state.metadata.get('sources', []), source_ids) + get_source_context(
            all_tool_call_sources,
            source_ids,
            include_content=False,
        )
        source_context = source_context.strip()
        if source_context:
            rag_content = await rag_template(
                await Config.get('rag.template'),
                source_context,
                user_message,
            )
            if RAG_SYSTEM_CONTEXT:
                state.form_data['messages'] = add_or_update_system_message(
                    rag_content, state.form_data['messages'], append=True
                )
            else:
                state.form_data['messages'] = add_or_update_user_message(
                    rag_content, state.form_data['messages'], append=False
                )
    tool_call_sources.clear()


def _get_request_messages_with_checkpoint(messages: list[dict]) -> list[dict]:
    request_messages = process_messages_with_output(messages)
    context_summary = next(
        (message['contextSummary'] for message in messages if message.get('contextSummary')),
        None,
    )
    if context_summary:
        request_messages.insert(
            1 if request_messages and request_messages[0].get('role') == 'system' else 0,
            {'role': 'system', 'content': f'[CONVERSATION SUMMARY]\n{context_summary}'},
        )
    return request_messages


async def _prepare_followup_request(
    state: StreamExecutionState,
    messages: list[dict],
    user_message: str,
) -> tuple[dict[str, Any], list[dict]]:
    new_form_data: dict[str, Any] = {
        **state.form_data,
        'stream': True,
        'metadata': state.metadata,
    }
    if state.metadata.get('resource_summary_task_required'):
        from weai.utils.chat_runtime.resource_context_preparation import apply_resource_summary_tool_choice

        apply_resource_summary_tool_choice(new_form_data, state.metadata)

    if ENABLE_RESPONSES_API_STATEFUL and state.last_response_id:
        system_message = get_system_message(state.form_data['messages'])
        new_form_data['messages'] = ([system_message] if system_message else []) + convert_output_to_messages(
            strip_tool_images(state.output, state.model),
            raw=True,
            reasoning_format=get_reasoning_format(state.model),
        )
        new_form_data['previous_response_id'] = state.last_response_id
        new_form_data = await convert_url_images_to_base64(new_form_data, user=state.user)
        new_form_data = normalize_messages_for_model(new_form_data)
        return new_form_data, messages

    tool_messages = convert_output_to_messages(
        strip_tool_images(state.output, state.model),
        raw=True,
        reasoning_format=get_reasoning_format(state.model),
        flatten_tool_images=True,
    )

    image_urls = []
    for message in tool_messages:
        if message.get('role') == 'tool' and isinstance(message.get('content'), list):
            text_parts = []
            for part in message['content']:
                if part.get('type') == 'input_text':
                    text_parts.append(part.get('text', ''))
                elif part.get('type') == 'input_image':
                    image_urls.append(part.get('image_url', ''))
            message['content'] = ''.join(text_parts)

    if state.current_usage and tool_messages:
        tool_messages[0]['usage'] = state.current_usage

    user_prompt = get_last_user_message_item(state.form_data['messages'])
    for message in messages:
        if message.get('contextSummary') and message.get('role') == 'user' and user_prompt:
            message.update(user_prompt)
    messages = [
        *[message for message in state.form_data['messages'] if message.get('role') == 'system'],
        *[message for message in messages if message.get('role') != 'system'],
        *tool_messages,
    ]

    if image_urls:
        messages.append(
            {
                'role': 'user',
                'content': [
                    {
                        'type': 'text',
                        'text': 'Here are the images from the tool results above. Please analyze them.',
                    },
                    *[{'type': 'image_url', 'image_url': {'url': url}} for url in image_urls],
                ],
            }
        )

    new_form_data['messages'] = _get_request_messages_with_checkpoint(messages)
    from weai.agent_runtime.request_budget import RequestBudgetLimits
    from weai.model_routing.model_capabilities import resolve_model_capabilities

    prep_char_budget = RequestBudgetLimits.from_environment().preparation_limit_chars
    state_caps = getattr(getattr(state.request, 'state', None), 'resource_model_capabilities', None)
    if isinstance(state_caps, dict) and 'context_window_tokens' in state_caps:
        avail_tokens = max(
            1,
            int(state_caps['context_window_tokens']) - int(state_caps.get('max_output_tokens', 4_096)),
        )
    else:
        resolved_caps = resolve_model_capabilities(
            str(state.form_data.get('model') or ''),
            '',
            (state.model.get('info') or {}).get('meta', {}).get('capabilities'),
        )
        avail_tokens = max(1, resolved_caps.context_window_tokens - resolved_caps.max_output_tokens)

    try:
        user_messages = [
            (message, message.get('content'))
            for message in messages
            if user_prompt and message.get('role') == 'user' and message.get('content') == user_prompt.get('content')
        ]
        summary_form_data = normalize_messages_for_model(
            await convert_url_images_to_base64({**new_form_data}, user=state.user)
        )
        try:
            for message, _ in user_messages:
                message['content'] = copy.deepcopy(message.get('content'))
                set_last_user_message_content(state.metadata.get('base_user_prompt') or user_message, [message])
            messages, context_summary, compacted = await compact_messages_for_request(
                state.request,
                summary_form_data,
                state.user,
                messages,
                state.metadata,
                state.form_data['model'],
                state.request.app.state.MODELS,
                bypass_system_prompt=True,
                force_char_budget=prep_char_budget,
                force_token_budget=avail_tokens,
            )
        finally:
            for message, content in user_messages:
                message['content'] = content
        if compacted:
            if user_prompt is not None:
                messages = [message for message in messages if message != user_prompt]
                messages.insert(
                    1 if messages and messages[0].get('role') == 'system' else 0,
                    dict(user_prompt),
                )
            checkpoint = next(idx for idx, message in enumerate(messages) if message.get('role') != 'system')
            messages[checkpoint] = {**messages[checkpoint], 'contextSummary': context_summary}
            new_form_data['messages'] = _get_request_messages_with_checkpoint(messages)
            state.output.append(
                {
                    'type': 'weai:context_compaction',
                    'id': output_id('cc'),
                    'call_id': next(message['tool_calls'][0]['id'] for message in messages if message.get('tool_calls')),
                    'summary': context_summary,
                }
            )
            await state.emit_output()
    except Exception:
        log.exception('Tool loop context compaction failed; keeping the current context')

    new_form_data = await convert_url_images_to_base64(new_form_data, user=state.user)
    new_form_data = normalize_messages_for_model(new_form_data)

    try:
        from weai.utils.context_compaction import prune_oversized_tool_history

        new_form_data, _ = prune_oversized_tool_history(
            new_form_data,
            prep_char_budget,
            max_tokens=avail_tokens,
            model=str(state.form_data.get('model') or ''),
        )
    except Exception:
        log.debug('Deterministic tool history pruning skipped', exc_info=True)

    return new_form_data, messages


async def run_tool_loop(
    state: StreamExecutionState,
    stream_body_handler,
) -> tuple[bool, list[dict]]:
    """Run iterative native tool calls until completion, pause, or budget exhaustion."""
    tool_call_iterations = 0
    max_tool_call_iterations = getattr(
        state.request.state,
        'max_tool_call_iterations',
        CHAT_RESPONSE_MAX_TOOL_CALL_ITERATIONS,
    )
    if state.metadata.get('resource_aware_files'):
        if state.metadata.get('ar_agent_enabled'):
            budget = state.metadata.get('resource_budget')
            agent_budget_calls = getattr(budget, 'max_model_calls', 40) if budget else 40
            max_tool_call_iterations = max(max_tool_call_iterations or agent_budget_calls, agent_budget_calls)
        else:
            max_tool_call_iterations = min(max_tool_call_iterations or 8, 8)

    tool_call_sources: list[dict[str, Any]] = []
    all_tool_call_sources: list[dict[str, Any]] = []
    user_message = get_last_user_message(state.form_data['messages'])
    messages = list(state.form_data['messages'])

    citations_enabled = (state.model.get('info', {}).get('meta', {}).get('capabilities') or {}).get('citations', True)

    base_system_prompt = state.metadata.get('base_system_prompt')
    if base_system_prompt is None:
        system_message = get_system_message(state.form_data['messages'])
        base_system_prompt = get_content_from_message(system_message) if system_message else None

    while state.tool_calls and (max_tool_call_iterations is None or tool_call_iterations < max_tool_call_iterations):
        tool_call_iterations += 1

        response_tool_calls, output_by_call_id = _stage_resolved_tool_calls(state, state.tool_calls.pop(0))
        paused, response_tool_calls = await _maybe_pause_for_ask_user_or_approval(state, response_tool_calls)
        if paused:
            return True, messages

        for call in response_tool_calls:
            staged_item = output_by_call_id.get(call['id'])
            if staged_item is not None and staged_item.get('status') == 'in_progress':
                staged_item['status'] = 'completed'

        await state.emit_output()

        staged_calls = [output_by_call_id[call['id']] for call in response_tool_calls]
        await _execute_and_append_tool_outputs(state, staged_calls, citations_enabled, tool_call_sources)

        if citations_enabled:
            await _update_citation_sources_context(
                state, tool_call_sources, all_tool_call_sources, user_message, base_system_prompt
            )

        await state.emit_output()

        try:
            new_form_data, messages = await _prepare_followup_request(state, messages, user_message)

            if state.metadata.get('resource_execution_requested'):
                from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline

                if not ResourceRequestPipeline.consume_model_call(state.metadata):
                    if state.metadata.get('ar_agent_enabled'):
                        log.info(
                            'Workspace agent turn reached model-call budget; pausing cleanly for Continue Response'
                        )
                        break
                    await state.emit_message_error(
                        'Resource task model-call budget is exhausted; the answer is incomplete.'
                    )
                    break

            res = await generate_chat_completion(
                state.request,
                new_form_data,
                state.user,
                bypass_system_prompt=True,
            )

            if isinstance(res, StreamingResponse):
                state.prior_output = list(state.full_output())
                if (
                    state.prior_output
                    and state.prior_output[-1].get('type') == 'message'
                    and state.prior_output[-1].get('status') == 'in_progress'
                ):
                    msg_parts = state.prior_output[-1].get('content', [])
                    if not msg_parts or (len(msg_parts) == 1 and not msg_parts[0].get('text', '').strip()):
                        state.prior_output.pop()
                state.output = []
                state.output_start = len(state.prior_output)
                try:
                    state.current_usage = await stream_body_handler(state, res, new_form_data)
                finally:
                    log_model_usage(state.request, state.user, state.form_data['model'], state.current_usage)
            elif getattr(res, 'status_code', 200) >= 400:
                await state.emit_message_error(get_stream_message_error_content(get_response_error_detail(res)))
                break
            else:
                break
        except Exception as e:
            error_content = get_stream_message_error_content(e)
            log.exception('Tool-call continuation failed: %s', error_content)
            await state.emit_message_error(error_content)
            break

    if max_tool_call_iterations is not None and state.tool_calls and tool_call_iterations >= max_tool_call_iterations:
        if state.metadata.get('ar_agent_enabled'):
            log.info(
                'Workspace agent turn reached iteration limit (%s); pausing cleanly for Continue Response',
                max_tool_call_iterations,
            )
        else:
            log.warning('Tool-call iteration limit reached (%s)', max_tool_call_iterations)
            await state.emit_message_error(f'Tool-call limit reached ({max_tool_call_iterations} iterations).')

    return False, messages
