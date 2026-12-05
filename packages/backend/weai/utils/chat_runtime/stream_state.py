"""Stream output state helpers and shared execution state for chat streaming."""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from starlette.responses import JSONResponse

from weai.env import ENABLE_CHAT_RESPONSE_STREAM_INPLACE_APPEND
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.tasks import append_response_stream, save_response_stream
from weai.utils.access_control import has_permission
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.json_codec import JSONCodec, dumps_bytes
from weai.utils.message_tree import get_last_assistant_message
from weai.utils.response import handle_responses_streaming_event, normalize_usage, update_usage_snapshot

DEFAULT_REASONING_TAGS = [
    ('<think>', '</think>'),
    ('<thinking>', '</thinking>'),
    ('<reason>', '</reason>'),
    ('<reasoning>', '</reasoning>'),
    ('<thought>', '</thought>'),
    ('<Thought>', '</Thought>'),
    ('<|begin_of_thought|>', '<|end_of_thought|>'),
    ('◁think▷', '◁/think▷'),
]

DEFAULT_SOLUTION_TAGS = [('<|begin_of_solution|>', '<|end_of_solution|>')]
DEFAULT_CODE_INTERPRETER_TAGS = [('<code_interpreter>', '</code_interpreter>')]


def _start_tag_pattern(start_tag: str) -> str:
    if start_tag.startswith('<') and start_tag.endswith('>'):
        return rf'<{re.escape(start_tag[1:-1])}(\s.*?)?>'
    return re.escape(start_tag)


def output_id(prefix: str) -> str:
    """Generate OR-style ID: prefix + 24-char hex UUID."""
    return f'{prefix}_{uuid4().hex[:24]}'


def combine_stream_outputs(continuing: bool, prior_output: list, output: list) -> list:
    """Merge the first assistant message across a continuation response."""
    if (
        continuing
        and prior_output
        and output
        and prior_output[-1].get('type') == output[0].get('type') == 'message'
        and prior_output[-1].get('role', 'assistant') == 'assistant'
        and output[0].get('role', 'assistant') == 'assistant'
    ):
        return [
            *prior_output[:-1],
            {
                **prior_output[-1],
                **output[0],
                'id': prior_output[-1].get('id'),
                'content': [*prior_output[-1].get('content', []), *output[0].get('content', [])],
            },
            *output[1:],
        ]
    return prior_output + output if prior_output else output


def get_stream_message_error_content(error):
    """Convert provider/route errors to the stable chat error payload shape."""
    if isinstance(error, HTTPException):
        error = error.detail
    elif isinstance(error, dict):
        error = error.get('detail', error)
    else:
        error = str(error)

    return error if isinstance(error, (str, dict)) else str(error)


def mark_stream_output_incomplete(output: list) -> list:
    """Mark unfinished stream items and tool calls without results as incomplete."""
    result_call_ids = {
        item.get('call_id') for item in output if item.get('type') == 'function_call_output' and item.get('call_id')
    }
    for item in output:
        is_running_tool_call = (
            item.get('type') == 'function_call'
            and item.get('status') == 'completed'
            and (item.get('call_id') or item.get('id')) not in result_call_ids
        )
        if item.get('status') == 'in_progress' or is_running_tool_call:
            item['status'] = 'incomplete'
    return output


def append_to_text_field(item: dict, key: str, value: str) -> None:
    # Default: keep the existing field intact until concatenation succeeds.
    # Non-string values and str subclasses also use this path to preserve errors.
    if not ENABLE_CHAT_RESPONSE_STREAM_INPLACE_APPEND or type(item[key]) is not str or type(value) is not str:
        item[key] += value
        return

    # Opt-in: dropping the dict's reference lets CPython extend an unshared str
    # in place. Only a host that is already out of memory can leave the field empty.
    text = item[key]
    item[key] = ''
    text += value
    item[key] = text


def merge_streamed_reasoning_details(target: list, details) -> None:
    items = details if isinstance(details, list) else [details]
    for item in items:
        if not isinstance(item, dict):
            continue

        index = item.get('index')
        existing = (
            next((detail for detail in target if detail.get('index') == index), None)
            if isinstance(index, int)
            else None
        )
        if existing is None:
            target.append(dict(item))
            continue

        for key, value in item.items():
            if key in ('text', 'summary') and isinstance(value, str) and isinstance(existing.get(key), str):
                append_to_text_field(existing, key, value)
            else:
                existing[key] = value


def _split_tool_calls(
    tool_calls: list[dict],
) -> list[dict]:
    """Expand tool calls whose arguments contain multiple back-to-back JSON objects.

    Some models (e.g. GPT-5.4) send multiple complete JSON argument objects
    under the same tool call index, producing concatenated invalid JSON like:
        '{"query":"A","count":5}{"query":"B","count":5}'

    Each such tool call is split into separate entries so each gets executed
    independently. Single-object arguments pass through unchanged.
    """

    def split_json_objects(raw: str) -> list[str]:
        if not isinstance(raw, str):
            raw = '' if raw is None else JSONCodec.dumps(raw)

        decoder = json.JSONDecoder()
        results = []
        position = 0

        while position < len(raw):
            while position < len(raw) and raw[position].isspace():
                position += 1
            if position >= len(raw):
                break
            try:
                _, end = decoder.raw_decode(raw, position)
                results.append(raw[position:end].strip())
                position = end
            except JSONCodec.JSONDecodeError:
                return [raw]

        return results or [raw]

    expanded = []
    for tool_call in tool_calls:
        function = tool_call.setdefault('function', {})
        arguments = function.get('arguments')
        if not isinstance(arguments, str):
            arguments = '' if arguments is None else JSONCodec.dumps(arguments)
            function['arguments'] = arguments
        split_arguments = split_json_objects(arguments)

        if len(split_arguments) <= 1:
            expanded.append(tool_call)
        else:
            for argument in split_arguments:
                cloned = copy.deepcopy(tool_call)
                cloned['id'] = f'call_{uuid4().hex[:24]}'
                cloned['function']['arguments'] = argument
                expanded.append(cloned)

    return expanded


RESPONSE_COMPLETION_RESPONSE_FIELDS = ('error', 'id', 'output', 'usage')


def get_response_completion_event_data(event: dict) -> dict:
    """Build the data payload for response:completion events."""
    response = event.get('response')
    if not isinstance(response, dict):
        return event

    response_data = {key: response[key] for key in RESPONSE_COMPLETION_RESPONSE_FIELDS if key in response}

    return {
        **event,
        'response': response_data,
    }


def get_response_data(response):
    if isinstance(response, list) and len(response) == 1:
        # If the response is a single-item list, unwrap it #17213
        response = response[0]

    if isinstance(response, JSONResponse):
        if isinstance(response.body, bytes):
            try:
                response_data = JSONCodec.loads(response.body.decode('utf-8', 'replace'))
            except JSONCodec.JSONDecodeError:
                response_data = {'error': {'detail': 'Invalid JSON response'}}
        else:
            response_data = response
    elif isinstance(response, dict):
        response_data = response
    else:
        response_data = None

    return response, response_data


def merge_events_into_response(response_data, events):
    if events and isinstance(events, list):
        extra_response = {}
        for event in events:
            if isinstance(event, dict):
                extra_response.update(event)
            else:
                extra_response[event] = True

        return {
            **extra_response,
            **response_data,
        }
    return response_data


def build_response_object(response, response_data):
    if isinstance(response, dict):
        return response_data
    if isinstance(response, JSONResponse):
        return JSONResponse(
            content=response_data,
            headers=response.headers,
            status_code=response.status_code,
        )
    return response


def update_assistant_message_from_stream(assistant_message, raw) -> bool:
    """Accumulate the message and report whether the chunk contains [DONE]."""
    line = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else raw
    if not isinstance(line, str):
        return False

    def append_output_text(item, text):
        parts = item.setdefault('content', [])
        if parts and parts[-1].get('type') == 'output_text':
            append_to_text_field(parts[-1], 'text', text)
        else:
            parts.append({'type': 'output_text', 'text': text})

    done = False
    for raw_part in line.splitlines():
        part = raw_part.removeprefix('data:').strip()
        if part == '[DONE]':
            done = True
            continue
        if not part:
            continue

        try:
            data = JSONCodec.loads(part)
        except Exception:
            continue

        if not isinstance(data, dict):
            continue

        if data.get('type', '').startswith('response.'):
            output, meta = handle_responses_streaming_event(data, assistant_message.get('output', []))
            if output:
                assistant_message['output'] = output
            if meta and meta.get('usage'):
                assistant_message['usage'] = update_usage_snapshot(assistant_message.get('usage'), meta['usage'])
            continue

        raw_usage = data.get('usage', {}) or {}
        raw_usage.update(data.get('timings', {}))
        if raw_usage:
            assistant_message['usage'] = update_usage_snapshot(assistant_message.get('usage'), raw_usage)

        for choice in data.get('choices', []):
            if choice.get('finish_reason'):
                assistant_message['finish_reason'] = choice['finish_reason']
            delta = choice.get('delta', {}) or {}
            content = delta.get('content')
            reasoning_content = delta.get('reasoning_content') or delta.get('reasoning') or delta.get('thinking')

            if reasoning_content:
                output = assistant_message.setdefault('output', [])
                if not output or output[-1].get('type') != 'reasoning':
                    output.append(
                        {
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
                    )

                append_output_text(output[-1], reasoning_content)

            if content:
                output = assistant_message.get('output')
                if output:
                    if output[-1].get('type') == 'reasoning':
                        output[-1]['status'] = 'completed'
                        output[-1]['ended_at'] = time.time()
                        output[-1]['duration'] = int(output[-1]['ended_at'] - output[-1]['started_at'])

                    if not output or output[-1].get('type') != 'message':
                        output.append(
                            {
                                'type': 'message',
                                'id': output_id('msg'),
                                'status': 'in_progress',
                                'role': 'assistant',
                                'content': [],
                            }
                        )

                    append_output_text(output[-1], content)

                if 'content' in assistant_message:
                    append_to_text_field(assistant_message, 'content', content)
                else:
                    assistant_message['content'] = '' + content

    return done


@dataclass
class StreamExecutionState:
    """Mutable stream state shared across stream parsing, tool loops, and finalization."""

    request: Any
    form_data: dict[str, Any]
    user: Any
    model: dict[str, Any]
    metadata: dict[str, Any]
    events: list[Any]
    event_emitter: Any
    event_caller: Any
    answer_gate: Any
    chat_id: str
    save_to_chat: bool
    continuing: bool
    response_stream_task_id: Any
    tag_output_transformer: Any
    message: dict[str, Any] | None
    tool_calls: list[list[dict[str, Any]]] = field(default_factory=list)
    content_parts: list[str] = field(default_factory=list)
    prior_output: list[dict[str, Any]] = field(default_factory=list)
    output: list[dict[str, Any]] = field(default_factory=list)
    output_start: int = 0
    usage: dict[str, Any] | None = None
    current_usage: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None
    last_response_id: str | None = None
    stream_size: int = 0
    snapshot_size: int = 0
    detect_reasoning_tags: bool = True
    reasoning_tags: list[tuple[str, str]] = field(default_factory=list)
    detect_code_interpreter: bool = False

    def full_output(self) -> list[dict[str, Any]]:
        return combine_stream_outputs(self.continuing, self.prior_output, self.output)

    async def save_current_response_stream(self) -> None:
        visible_output = self.answer_gate.present(self.full_output()) if self.answer_gate else self.full_output()
        self.stream_size = self.snapshot_size = await save_response_stream(
            self.request.app.state.redis,
            self.response_stream_task_id,
            self.chat_id,
            self.metadata.get('message_id'),
            visible_output,
        )

    async def save_response_delta(self, delta: dict[str, Any]) -> None:
        if not self.stream_size or not self.request.app.state.redis:
            return
        # Continue merges items; code blocks write to `code`, not the event's text field.
        if (
            self.continuing
            or not isinstance(delta.get('delta'), str)
            or any(item.get('type') == 'weai:code_interpreter' for item in self.output)
        ):
            self.stream_size = 0
            return
        line = dumps_bytes(delta) + b'\n'
        if self.stream_size + len(line) <= self.snapshot_size * 2 and await append_response_stream(
            self.request.app.state.redis, self.response_stream_task_id, line, self.stream_size
        ):
            self.stream_size += len(line)
        else:
            # Snapshot after the whole provider chunk, which may update several items.
            self.stream_size = 0

    async def emit_message_error(self, error_content: Any) -> None:
        if self.save_to_chat:
            await Chats.upsert_message_to_chat_by_id_and_message_id(
                self.metadata['chat_id'],
                self.metadata['message_id'],
                {'error': {'content': error_content}},
            )
        await self.event_emitter(
            {
                'type': 'chat:message:error',
                'data': {'error': {'content': error_content}},
            }
        )

    async def emit_output(self) -> None:
        await self.save_current_response_stream()
        # Channels publish whole messages; Continue can merge into the preceding item.
        snapshot = self.continuing or (self.metadata.get('chat_id') or '').startswith('channel:')
        frontend_output = []
        for item in self.full_output() if snapshot else self.full_output()[self.output_start :]:
            if item.get('type') == 'function_call_output':
                # input_image parts are for the LLM only, via convert_output_to_messages
                item = {
                    **item,
                    'output': [part for part in item.get('output', []) if part.get('type') != 'input_image'],
                }
            frontend_output.append(item)

        if snapshot:
            await self.event_emitter(
                {
                    'type': 'chat:completion',
                    'data': {'output': frontend_output, 'flush': True},
                }
            )
            return

        for output_index, item in enumerate(frontend_output, start=self.output_start):
            await self.event_emitter(
                {
                    'type': 'response:completion',
                    'data': {
                        'type': 'response.output_item.done',
                        'output_index': output_index,
                        'item': item,
                    },
                }
            )

    @classmethod
    async def create(cls, ctx: dict[str, Any]) -> StreamExecutionState:
        from weai.utils.chat_runtime.stream_tags import TagOutputTransformer

        request = ctx['request']
        form_data = ctx['form_data']
        user = ctx['user']
        model = ctx['model']
        metadata = ctx['metadata']
        events = ctx['events']
        event_emitter = ctx['event_emitter']
        event_caller = ctx['event_caller']
        answer_gate = ctx.get('resource_answer_gate')
        chat_id = metadata.get('chat_id') or ''
        save_to_chat = is_saved_chat_id(chat_id)
        continuing = bool(metadata.get('assistant_message_id'))
        response_stream_task_id = metadata.get('task_id') or metadata.get('message_id')

        message = (
            ctx.get('assistant_message')
            if continuing
            else (
                await Chats.get_message_by_id_and_message_id(metadata['chat_id'], metadata['message_id'])
                if save_to_chat
                else None
            )
        )

        last_assistant_message = None
        try:
            if form_data['messages'][-1]['role'] == 'assistant':
                last_assistant_message = get_last_assistant_message(form_data['messages'])
        except Exception:
            pass

        initial_content = (
            message.get('content', '') if message else last_assistant_message if last_assistant_message else ''
        )
        content_parts = [initial_content] if initial_content else []

        existing_output = message.get('output') if message else None
        prior_output: list[dict[str, Any]] = []
        if existing_output and metadata.get('assistant_message_id'):
            prior_output = list(existing_output)
            if (
                prior_output
                and prior_output[-1].get('type') == 'message'
                and prior_output[-1].get('status') == 'in_progress'
            ):
                msg_parts = prior_output[-1].get('content', [])
                if not msg_parts or (len(msg_parts) == 1 and not msg_parts[0].get('text', '')):
                    prior_output.pop()
            output: list[dict[str, Any]] = []
            content_parts = []
        elif existing_output:
            output = existing_output
        elif initial_content:
            output = [
                {
                    'type': 'message',
                    'id': output_id('msg'),
                    'status': 'in_progress',
                    'role': 'assistant',
                    'content': [{'type': 'output_text', 'text': initial_content}],
                }
            ]
            if not continuing:
                # the client needs this item before the first delta arrives
                await event_emitter({'type': 'chat:completion', 'data': {'output': output}})
        else:
            output = []

        if continuing and not prior_output:
            # Keep the prefix separate from provider output indices and tool follow-up messages.
            prior_output, output = output, []
            content_parts = []

        usage = normalize_usage((message or {}).get('usage') or {}) if existing_output else None

        reasoning_tags_param = metadata.get('params', {}).get('reasoning_tags')
        detect_reasoning_tags = reasoning_tags_param is not False
        reasoning_tags: list[tuple[str, str]] = []
        if detect_reasoning_tags:
            if isinstance(reasoning_tags_param, list) and len(reasoning_tags_param) == 2:
                reasoning_tags = [(reasoning_tags_param[0], reasoning_tags_param[1])]
            else:
                reasoning_tags = DEFAULT_REASONING_TAGS

        features = metadata.get('features', {}) or {}
        model_capabilities = model.get('info', {}).get('meta', {}).get('capabilities') or {}
        builtin_tools_meta = model.get('info', {}).get('meta', {}).get('builtinTools', {})
        detect_code_interpreter = (
            metadata.get('params', {}).get('function_calling') == 'legacy'
            and bool(features.get('code_interpreter'))
            and builtin_tools_meta.get('code_interpreter', True)
            and await Config.get('code_interpreter.enable')
            and model_capabilities.get('code_interpreter', True)
            and (
                getattr(user, 'role', None) == 'admin'
                or await has_permission(
                    getattr(user, 'id', ''),
                    'features.code_interpreter',
                    await Config.get('user.permissions'),
                )
            )
        )

        return cls(
            request=request,
            form_data=form_data,
            user=user,
            model=model,
            metadata=metadata,
            events=events,
            event_emitter=event_emitter,
            event_caller=event_caller,
            answer_gate=answer_gate,
            chat_id=chat_id,
            save_to_chat=save_to_chat,
            continuing=continuing,
            response_stream_task_id=response_stream_task_id,
            tag_output_transformer=TagOutputTransformer(),
            message=message,
            content_parts=content_parts,
            prior_output=prior_output,
            output=output,
            output_start=len(prior_output),
            usage=usage,
            detect_reasoning_tags=detect_reasoning_tags,
            reasoning_tags=reasoning_tags,
            detect_code_interpreter=bool(detect_code_interpreter),
        )
