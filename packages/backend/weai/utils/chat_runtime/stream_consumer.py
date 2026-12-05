"""SSE/Responses/ChatCompletions stream consumer and tag state machine."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from weai.env import (
    CHAT_RESPONSE_STREAM_DELTA_CHUNK_SIZE,
    ENABLE_CHAT_RESPONSE_BASE64_IMAGE_URL_CONVERSION,
    ENABLE_RESPONSES_API_STATEFUL,
)
from weai.models.chats.repository import Chats
from weai.utils.chat_runtime.image_inputs import get_image_urls
from weai.utils.chat_runtime.response_delta import ResponseDeltaBuffer
from weai.utils.chat_runtime.stream_state import (
    DEFAULT_CODE_INTERPRETER_TAGS,
    DEFAULT_SOLUTION_TAGS,
    StreamExecutionState,
    _split_tool_calls,
    append_to_text_field,
    get_response_completion_event_data,
    merge_streamed_reasoning_details,
    output_id,
)
from weai.utils.files import convert_markdown_base64_images
from weai.utils.json_codec import JSONCodec
from weai.utils.message_tree import get_reasoning_details
from weai.utils.response import (
    get_response_delta_key,
    handle_responses_streaming_event,
    merge_usage,
    normalize_usage,
    update_usage_snapshot,
)

log = logging.getLogger(__name__)


async def _handle_plain_json_error_line(state: StreamExecutionState, raw_line: str) -> None:
    # Some upstreams return plain JSON error lines in a streaming response (without SSE `data:` prefix).
    try:
        raw_obj = JSONCodec.loads(raw_line)
        raw_error = raw_obj.get('error') if isinstance(raw_obj, dict) else None
        if raw_error:
            if state.save_to_chat:
                try:
                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                        state.metadata['chat_id'],
                        state.metadata['message_id'],
                        {'error': {'content': raw_error}},
                    )
                except Exception:
                    pass
            await state.event_emitter({'type': 'chat:completion', 'data': {'error': raw_error}})
    except Exception:
        pass


async def _handle_responses_api_event(
    state: StreamExecutionState,
    data: dict[str, Any],
    prior_usage: dict[str, Any] | None,
    delta_buffer: ResponseDeltaBuffer,
    emit_response_completion_event,
) -> None:
    response_data_type = data.get('type', '')
    response_data_is_delta = response_data_type.endswith('.delta')
    state.output, response_metadata = handle_responses_streaming_event(data, state.output)

    if not response_data_is_delta:
        await delta_buffer.flush_pending()

    # Emit citation sources from finalized output items
    if response_data_type == 'response.output_item.done':
        item = data.get('item', {})
        if item.get('type') == 'message':
            for part in item.get('content', []):
                for annotation in part.get('annotations', []):
                    if annotation.get('type') == 'url_citation':
                        url_citation = annotation.get('url_citation', annotation)
                        url = url_citation.get('url', '')
                        title = url_citation.get('title', url)
                        if url:
                            await state.event_emitter(
                                {
                                    'type': 'source',
                                    'data': {
                                        'source': {'name': title, 'url': url},
                                        'document': [title],
                                        'metadata': [{'source': url, 'name': title}],
                                    },
                                }
                            )

    if response_metadata:
        if ENABLE_RESPONSES_API_STATEFUL:
            response_id = response_metadata.pop('response_id', None)
            if response_id:
                state.last_response_id = response_id

        if response_metadata.get('usage'):
            state.current_usage = update_usage_snapshot(state.current_usage, response_metadata['usage'])
            state.usage = merge_usage(prior_usage, state.current_usage)
            response_metadata['usage'] = state.usage

        if response_metadata.get('error'):
            log.error('Provider returned error (streaming): %s', response_metadata['error'])
            if state.save_to_chat:
                try:
                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                        state.metadata['chat_id'],
                        state.metadata['message_id'],
                        {'error': {'content': response_metadata['error']}},
                    )
                except Exception:
                    pass
            await state.event_emitter(
                {
                    'type': 'chat:completion',
                    'data': {'error': response_metadata['error']},
                }
            )

    await emit_response_completion_event(data)

    if response_metadata and response_metadata.get('usage'):
        await state.event_emitter(
            {
                'type': 'chat:completion',
                'data': {'usage': state.usage},
            }
        )


async def _accumulate_delta_tool_calls(
    state: StreamExecutionState,
    delta_tool_calls: list[dict[str, Any]],
    response_tool_calls: list[dict[str, Any]],
    emit_response_completion_event,
) -> None:
    for delta_tool_call in delta_tool_calls:
        tool_call_index = delta_tool_call.get('index')
        if tool_call_index is None:
            continue

        current_response_tool_call = next(
            (tc for tc in response_tool_calls if tc.get('index') == tool_call_index),
            None,
        )

        if current_response_tool_call is None:
            delta_tool_call.setdefault('function', {})
            if delta_tool_call['function'].get('name') is None:
                delta_tool_call['function']['name'] = ''
            delta_tool_call['id'] = delta_tool_call.get('id') or output_id('fc')
            # Some providers restart tool call ids on every round
            if any(
                item.get('type') == 'function_call' and item.get('call_id') == delta_tool_call['id']
                for item in state.full_output()
            ):
                delta_tool_call['id'] = output_id('fc')
            delta_arguments = delta_tool_call['function'].get('arguments')
            if not isinstance(delta_arguments, str):
                delta_tool_call['function']['arguments'] = (
                    '' if delta_arguments is None else JSONCodec.dumps(delta_arguments)
                )
            response_tool_calls.append(delta_tool_call)
        else:
            delta_name = delta_tool_call.get('function', {}).get('name')
            delta_arguments = delta_tool_call.get('function', {}).get('arguments')
            if delta_name:
                current_response_tool_call['function']['name'] = delta_name
            if delta_arguments is not None:
                if not isinstance(delta_arguments, str):
                    delta_arguments = JSONCodec.dumps(delta_arguments)
                current_response_tool_call.setdefault('function', {})
                if not isinstance(current_response_tool_call['function'].get('arguments'), str):
                    current_response_tool_call['function']['arguments'] = ''
                append_to_text_field(current_response_tool_call['function'], 'arguments', delta_arguments)

    if not response_tool_calls:
        return

    output_by_call_id = {
        item.get('call_id'): (idx, item)
        for idx, item in enumerate(state.output)
        if item.get('type') == 'function_call'
    }

    for tc in response_tool_calls:
        call_id = tc.get('id') or output_id('fc')
        tc['id'] = call_id
        func = tc.get('function', {})
        if call_id in output_by_call_id:
            output_index, item = output_by_call_id[call_id]
            if func.get('name', item.get('name', '')) != item.get('name'):
                state.stream_size = 0
            item['name'] = func.get('name', item.get('name', ''))
            item['arguments'] = func.get('arguments', item.get('arguments', ''))
            item['status'] = 'in_progress'
        else:
            output_index = len(state.output)
            item = {
                'type': 'function_call',
                'id': call_id,
                'call_id': call_id,
                'name': func.get('name', ''),
                'arguments': '',
                'status': 'in_progress',
            }
            state.output.append(item)
            output_by_call_id[call_id] = (output_index, item)
            await emit_response_completion_event(
                {
                    'type': 'response.output_item.added',
                    'output_index': output_index,
                    'item': item.copy(),
                }
            )
            item['arguments'] = func.get('arguments', '')

    for delta_tool_call in delta_tool_calls:
        tool_call_index = delta_tool_call.get('index')
        current_response_tool_call = next(
            (tc for tc in response_tool_calls if tc.get('index') == tool_call_index),
            None,
        )
        if not current_response_tool_call:
            continue
        call_id = current_response_tool_call.get('id')
        output_index, _ = output_by_call_id.get(call_id, (len(state.output) - 1, {}))
        delta_arguments = delta_tool_call.get('function', {}).get('arguments')
        if delta_arguments is not None:
            if not isinstance(delta_arguments, str):
                delta_arguments = JSONCodec.dumps(delta_arguments)
            await emit_response_completion_event(
                {
                    'type': 'response.function_call_arguments.delta',
                    'item_id': call_id,
                    'output_index': output_index,
                    'delta': delta_arguments,
                }
            )


async def _handle_delta_reasoning(
    state: StreamExecutionState,
    delta: dict[str, Any],
    data: dict[str, Any] | None,
    delta_buffer: ResponseDeltaBuffer,
    emit_response_completion_event,
) -> dict[str, Any] | None:
    reasoning_content = delta.get('reasoning_content') or delta.get('reasoning') or delta.get('thinking')
    if reasoning_content and not isinstance(reasoning_content, str):
        reasoning_content = f'{reasoning_content}'
    reasoning_details = get_reasoning_details(delta)
    reasoning_detail_items = (
        [item for item in reasoning_details if isinstance(item, dict)]
        if isinstance(reasoning_details, list)
        else [reasoning_details]
        if isinstance(reasoning_details, dict)
        else []
    )
    existing_reasoning_item = next(
        (item for item in reversed(state.output) if item.get('type') == 'reasoning'),
        None,
    )
    message_index = next(
        (i for i, item in enumerate(state.output) if item.get('type') == 'message'),
        None,
    )
    if not (
        reasoning_content
        or (
            reasoning_detail_items
            and (
                existing_reasoning_item
                or any(item.get('text') or item.get('summary') or item.get('data') for item in reasoning_detail_items)
            )
        )
    ):
        return data

    reasoning_item = (
        existing_reasoning_item
        if (reasoning_detail_items and not reasoning_content) or message_index is not None
        else None
    )

    if reasoning_item is None:
        if not state.output or state.output[-1].get('type') != 'reasoning':
            reasoning_item = {
                'type': 'reasoning',
                'id': output_id('r'),
                'status': 'in_progress',
                'start_tag': '<think>',
                'end_tag': '</think>',
                'attributes': {'type': 'reasoning_content'},
                'content': [],
                'summary': None,
                'started_at': time.time(),
            }
            if message_index is not None:
                reasoning_item['ended_at'] = time.time()
                reasoning_item['duration'] = 0
                reasoning_item['status'] = 'completed'
                state.output.insert(message_index, reasoning_item)
            else:
                state.output.append(reasoning_item)
            await emit_response_completion_event(
                {
                    'type': 'response.output_item.added',
                    'output_index': state.output.index(reasoning_item),
                    'item': reasoning_item.copy(),
                }
            )
        else:
            reasoning_item = state.output[-1]

    if reasoning_content:
        parts = reasoning_item.get('content', [])
        if parts and parts[-1].get('type') == 'output_text':
            append_to_text_field(parts[-1], 'text', reasoning_content)
        else:
            reasoning_item['content'] = [{'type': 'output_text', 'text': reasoning_content}]

        reasoning_index = state.output.index(reasoning_item)
        delta_payload = {
            'type': 'response.reasoning_text.delta',
            'item_id': reasoning_item.get('id'),
            'output_index': reasoning_index,
            'content_index': max(len(reasoning_item.get('content', [])) - 1, 0),
            'delta': reasoning_content,
        }
        await emit_response_completion_event(delta_payload)
        data = None

    if reasoning_detail_items:
        merge_streamed_reasoning_details(reasoning_item.setdefault('reasoning_details', []), reasoning_detail_items)
        await delta_buffer.flush_pending()
        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})
        state.stream_size = 0
        data = None

    return data


async def _handle_delta_content_and_tags(
    state: StreamExecutionState,
    value: Any,
    delta_buffer: ResponseDeltaBuffer,
    emit_response_completion_event,
) -> tuple[dict[str, Any] | None, str, bool]:
    if not isinstance(value, str):
        value = f'{value}'

    if (
        state.output
        and state.output[-1].get('type') == 'reasoning'
        and state.output[-1].get('attributes', {}).get('type') == 'reasoning_content'
    ):
        reasoning_item = state.output[-1]
        reasoning_item['ended_at'] = time.time()
        reasoning_item['duration'] = int(reasoning_item['ended_at'] - reasoning_item['started_at'])
        reasoning_item['status'] = 'completed'
        await emit_response_completion_event(
            {
                'type': 'response.output_item.done',
                'output_index': len(state.output) - 1,
                'item': reasoning_item.copy(),
            }
        )
        state.output.append(
            {
                'type': 'message',
                'id': output_id('msg'),
                'status': 'in_progress',
                'role': 'assistant',
                'content': [{'type': 'output_text', 'text': ''}],
            }
        )

    if ENABLE_CHAT_RESPONSE_BASE64_IMAGE_URL_CONVERSION:
        value = await convert_markdown_base64_images(
            state.request,
            value,
            {'chat_id': state.metadata.get('chat_id', None), 'message_id': state.metadata.get('message_id', None)},
            state.user,
        )

    # closure/list append + join once at read is O(n)
    state.content_parts.append(value)

    # Continue the open tag block so its start tag is not re-detected on each chunk.
    last_item = state.output[-1] if state.output else None
    last_item_type = last_item.get('type', '') if last_item else ''
    inside_tag_block = (
        last_item is not None
        and last_item.get('status') == 'in_progress'
        and last_item.get('attributes', {}).get('type') != 'reasoning_content'
        and (
            last_item_type == 'reasoning'
            or last_item_type == 'weai:code_interpreter'
            or (last_item_type == 'message' and last_item.get('_tag_type') is not None)
        )
    )

    if inside_tag_block:
        if last_item_type == 'weai:code_interpreter':
            last_item['code'] = last_item.get('code', '') + value
        elif last_item_type == 'reasoning':
            parts = last_item.get('content', [])
            if parts and parts[-1].get('type') == 'output_text':
                append_to_text_field(parts[-1], 'text', value)
            else:
                last_item['content'] = [{'type': 'output_text', 'text': value}]
        else:
            msg_parts = last_item.get('content', [])
            if msg_parts and msg_parts[-1].get('type') == 'output_text':
                append_to_text_field(msg_parts[-1], 'text', value)
            else:
                last_item['content'] = [{'type': 'output_text', 'text': value}]
    else:
        if not state.output or state.output[-1].get('type') != 'message':
            state.output.append(
                {
                    'type': 'message',
                    'id': output_id('msg'),
                    'status': 'in_progress',
                    'role': 'assistant',
                    'content': [{'type': 'output_text', 'text': ''}],
                }
            )
        msg_parts = state.output[-1].get('content', [])
        if msg_parts and msg_parts[-1].get('type') == 'output_text':
            append_to_text_field(msg_parts[-1], 'text', value)
        else:
            state.output[-1]['content'] = [{'type': 'output_text', 'text': value}]

    tag_output = None

    if state.detect_reasoning_tags:
        if not any(item.get('attributes', {}).get('type') == 'reasoning_content' for item in state.output):
            tag_output, _ = state.tag_output_transformer.transform('reasoning', state.reasoning_tags, state.output)

        solution_output, _ = state.tag_output_transformer.transform('solution', DEFAULT_SOLUTION_TAGS, state.output)
        if solution_output is not None:
            tag_output = solution_output

    if state.detect_code_interpreter:
        code_output, end = state.tag_output_transformer.transform(
            'code_interpreter', DEFAULT_CODE_INTERPRETER_TAGS, state.output
        )
        if code_output is not None:
            tag_output = code_output
        if end:
            return None, 'content', True

    target_index = len(state.output) - 1
    target_item = state.output[target_index] if target_index >= 0 else {}
    target_content = target_item.get('content', [])
    content_index = max(len(target_content) - 1, 0)
    delta_event_type = (
        'response.reasoning_text.delta' if target_item.get('type') == 'reasoning' else 'response.output_text.delta'
    )
    data = {
        'type': delta_event_type,
        'item_id': target_item.get('id'),
        'output_index': target_index,
        'content_index': content_index,
        'delta': value,
    }
    delta_type = delta_event_type

    # the raw chunk still carries the tag text: resend the cleaned output instead
    if tag_output is not None:
        await delta_buffer.flush_pending()
        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})
        state.stream_size = 0
        data = None

    return data, delta_type, False


async def _finalize_stream_output(
    state: StreamExecutionState,
    response_tool_calls: list[dict[str, Any]],
    emit_response_completion_event,
) -> None:
    if state.output:
        if state.output[-1].get('type') == 'message' and not state.continuing:
            parts = state.output[-1].get('content', [])
            if parts and parts[-1].get('type') == 'output_text':
                parts[-1]['text'] = parts[-1]['text'].strip()
                if not parts[-1]['text']:
                    state.output.pop()
                    if not state.output:
                        state.output.append(
                            {
                                'type': 'message',
                                'id': output_id('msg'),
                                'status': 'in_progress',
                                'role': 'assistant',
                                'content': [{'type': 'output_text', 'text': ''}],
                            }
                        )

        if state.output[-1].get('type') == 'reasoning':
            reasoning_item = state.output[-1]
            if reasoning_item.get('ended_at') is None:
                reasoning_item['ended_at'] = time.time()
                if reasoning_item.get('started_at') is not None:
                    reasoning_item['duration'] = int(reasoning_item['ended_at'] - reasoning_item['started_at'])
                reasoning_item['status'] = 'completed'

    if response_tool_calls:
        for tc in response_tool_calls:
            call_id = tc.get('id', '')
            arguments = tc.get('function', {}).get('arguments', '{}')
            for output_index, item in enumerate(state.output):
                if item.get('type') == 'function_call' and item.get('call_id') == call_id:
                    item['arguments'] = arguments
                    item['status'] = 'completed'
                    await emit_response_completion_event(
                        {
                            'type': 'response.function_call_arguments.done',
                            'item_id': item.get('id'),
                            'output_index': output_index,
                            'arguments': arguments,
                        }
                    )
                    await emit_response_completion_event(
                        {
                            'type': 'response.output_item.done',
                            'output_index': output_index,
                            'item': item.copy(),
                        }
                    )
                    break
        state.tool_calls.append(_split_tool_calls(response_tool_calls))

    # Responses API path: extract function_call items from output
    if not response_tool_calls and state.output:
        handled_call_ids = {
            item.get('call_id')
            for item in (state.prior_output + state.output)
            if item.get('type') == 'function_call_output'
        }
        responses_api_tool_calls = []
        for item in state.output:
            call_id = item.get('call_id') or item.get('id') or output_id('fc')
            if item.get('type') == 'function_call' and call_id not in handled_call_ids:
                arguments = item.get('arguments', '{}')
                responses_api_tool_calls.append(
                    {
                        'id': call_id,
                        'index': len(responses_api_tool_calls),
                        'function': {
                            'name': item.get('name', ''),
                            'arguments': arguments if isinstance(arguments, str) else JSONCodec.dumps(arguments),
                        },
                    }
                )
        if responses_api_tool_calls:
            state.tool_calls.append(_split_tool_calls(responses_api_tool_calls))


async def stream_body_handler(
    state: StreamExecutionState,
    response: Any,
    current_form_data: dict[str, Any],
) -> dict[str, Any]:
    """Consume an SSE/Responses/ChatCompletions body iterator into `state`."""
    response_tool_calls: list[dict[str, Any]] = []
    prior_usage = state.usage
    state.current_usage = {}
    state.form_data['model'] = current_form_data['model']

    delta_chunk_size = max(
        CHAT_RESPONSE_STREAM_DELTA_CHUNK_SIZE,
        int(state.metadata.get('params', {}).get('stream_delta_chunk_size') or 1),
    )
    delta_buffer = ResponseDeltaBuffer(
        event_emitter=state.event_emitter,
        save_response_delta=state.save_response_delta,
        get_response_delta_key=get_response_delta_key,
        full_output=state.full_output,
        continuing=state.continuing,
        delta_chunk_size=delta_chunk_size,
        prior_output=state.prior_output,
        append_to_text_field=append_to_text_field,
    )

    async def emit_response_completion_event(response_data: dict[str, Any]) -> None:
        if response_data.get('type', '').endswith('.delta'):
            await delta_buffer.queue(response_data, response_data.get('type', 'response.delta'))
            return

        response_data = delta_buffer.with_prior_output(response_data)
        await delta_buffer.flush_pending()
        await state.event_emitter(
            {
                'type': 'chat:completion' if state.continuing else 'response:completion',
                'data': {'output': state.full_output()}
                if state.continuing
                else get_response_completion_event_data(response_data),
            }
        )
        state.stream_size = 0

    async for line in response.body_iterator:
        line = line.decode('utf-8', 'replace') if isinstance(line, bytes) else line
        data = line

        if not data or data.isspace():
            continue

        if not data.startswith('data:'):
            await _handle_plain_json_error_line(state, data)
            continue

        data = data[5:].strip()

        try:
            data = JSONCodec.loads(data)

            if data:
                delta = None
                delta_type = 'content'

                if 'event' in data and not getattr(state.request.state, 'direct', False):
                    await state.event_emitter(data.get('event', {}))

                if 'selected_model_id' in data:
                    state.form_data['model'] = data['selected_model_id']
                    if state.save_to_chat:
                        await Chats.upsert_message_to_chat_by_id_and_message_id(
                            state.metadata['chat_id'],
                            state.metadata['message_id'],
                            {'selectedModelId': state.form_data['model']},
                            touch=False,
                        )
                    await state.event_emitter({'type': 'chat:completion', 'data': data})
                elif data.get('type', '').startswith('response.') or data.get('type', '') == 'error':
                    await _handle_responses_api_event(
                        state, data, prior_usage, delta_buffer, emit_response_completion_event
                    )
                    continue
                else:
                    choices = data.get('choices', [])

                    raw_usage = data.get('usage', {}) or {}
                    raw_usage.update(data.get('timings', {}))  # llama.cpp
                    if raw_usage:
                        state.current_usage = update_usage_snapshot(state.current_usage, raw_usage)
                        state.usage = merge_usage(prior_usage, state.current_usage)
                        await state.event_emitter({'type': 'chat:completion', 'data': {'usage': state.usage}})

                    if not choices:
                        error = data.get('error', {})
                        if error:
                            log.error('Provider returned error (streaming): %s', error)
                            if state.save_to_chat:
                                try:
                                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                                        state.metadata['chat_id'],
                                        state.metadata['message_id'],
                                        {'error': {'content': error}},
                                    )
                                except Exception:
                                    pass
                            await state.event_emitter({'type': 'chat:completion', 'data': {'error': error}})
                        continue

                    if choices[0].get('finish_reason'):
                        state.finish_reason = choices[0]['finish_reason']

                    delta = choices[0].get('delta', {})
                    delta_type = 'content'

                    annotations = delta.get('annotations')
                    if annotations:
                        for annotation in annotations:
                            if annotation.get('type') == 'url_citation' and 'url_citation' in annotation:
                                url_citation = annotation['url_citation']
                                url = url_citation.get('url', '')
                                title = url_citation.get('title', url)
                                await state.event_emitter(
                                    {
                                        'type': 'source',
                                        'data': {
                                            'source': {'name': title, 'url': url},
                                            'document': [title],
                                            'metadata': [{'source': url, 'name': title}],
                                        },
                                    }
                                )

                    delta_tool_calls = delta.get('tool_calls', None)
                    if delta_tool_calls:
                        await _accumulate_delta_tool_calls(
                            state, delta_tool_calls, response_tool_calls, emit_response_completion_event
                        )
                        if response_tool_calls:
                            data = None
                            delta_type = 'tool_call'

                    delta_images = delta.get('images')
                    image_urls = (
                        await get_image_urls(delta_images, state.request, state.metadata, state.user)
                        if delta_images
                        else []
                    )
                    if image_urls:
                        image_file_list = [{'type': 'image', 'url': url} for url in image_urls]
                        message_files = image_file_list
                        if state.save_to_chat:
                            message_files = await Chats.add_message_files_by_id_and_message_id(
                                state.metadata['chat_id'],
                                state.metadata['message_id'],
                                image_file_list,
                            )
                            if message_files is None:
                                message_files = image_file_list

                        await state.event_emitter(
                            {
                                'type': 'chat:message:files',
                                'data': {'files': message_files},
                            }
                        )

                    value = delta.get('content')
                    data = await _handle_delta_reasoning(
                        state, delta, data, delta_buffer, emit_response_completion_event
                    )

                    if value:
                        data, delta_type, should_break = await _handle_delta_content_and_tags(
                            state, value, delta_buffer, emit_response_completion_event
                        )
                        if should_break:
                            break

                if delta and data:
                    await delta_buffer.queue(data, delta_type)
                elif data:
                    await state.event_emitter({'type': 'chat:completion', 'data': data})
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as e:
            done = 'data: [DONE]' in line
            if not done:
                log.debug('Error: %s', e)
                state.stream_size = 0
                continue
        finally:
            if not state.stream_size or not state.request.app.state.redis:
                await state.save_current_response_stream()

    await delta_buffer.flush_pending()
    await _finalize_stream_output(state, response_tool_calls, emit_response_completion_event)
    await state.save_current_response_stream()

    if not state.current_usage:
        state.usage = {**(state.usage or {}), 'incomplete': True}
    return normalize_usage(state.current_usage)
