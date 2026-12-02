"""OpenAI-compatible Chat Completions and Responses ModelService adapter."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx
from openai import AsyncOpenAI

from harness.kernel.service import ServiceKey
from harness.plugins.models import (
    ModelProviderError,
    assert_not_ollama,
    blocks_to_text,
    count_content_tokens,
    deterministic_dumps,
    estimate_tokens,
    is_context_overflow_error,
    is_transient_model_error,
    normalize_tool_schema,
)
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.types import (
    ChatMessage,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

WireFormat = Literal['chat', 'responses']


@dataclass(frozen=True, slots=True)
class OpenAIModelConfig:
    """Configuration for OpenAIModelPlugin."""

    api_key: str = ''
    base_url: str | None = None
    default_model: str = 'gpt-4o-mini'
    wire_format: WireFormat = 'chat'
    timeout_s: float = 60.0
    include_usage: bool = True
    organization: str | None = None


def _resolve_config(config: Any) -> OpenAIModelConfig:
    if config is None:
        resolved = OpenAIModelConfig()
    elif isinstance(config, OpenAIModelConfig):
        resolved = config
    elif isinstance(config, Mapping):
        resolved = OpenAIModelConfig(
            api_key=str(config.get('api_key', '')),
            base_url=config.get('base_url'),
            default_model=str(config.get('default_model', 'gpt-4o-mini')),
            wire_format=config.get('wire_format', 'chat'),
            timeout_s=float(config.get('timeout_s', 60.0)),
            include_usage=bool(config.get('include_usage', True)),
            organization=config.get('organization'),
        )
    else:
        raise TypeError(f'Unsupported OpenAIModelPlugin config: {type(config).__name__}')
    if resolved.wire_format not in ('chat', 'responses'):
        raise ValueError(f'Unsupported OpenAI wire_format: {resolved.wire_format!r}')
    assert_not_ollama(model=resolved.default_model, base_url=resolved.base_url, provider='openai')
    return resolved


def _parse_tool_arguments(raw_args: str) -> dict[str, Any]:
    stripped = raw_args.strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
        return {'_value': parsed}
    except json.JSONDecodeError:
        return {'_raw_arguments': raw_args}


def _convert_chat_messages(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg.content, str):
            entry: dict[str, Any] = {'role': msg.role, 'content': msg.content}
            if msg.name:
                entry['name'] = msg.name
            if msg.role == 'tool' and 'call_id' in msg.metadata:
                entry['tool_call_id'] = str(msg.metadata['call_id'])
            converted.append(entry)
            continue

        if msg.role == 'tool':
            _append_tool_result_messages(converted, msg)
            continue

        _append_structured_chat_message(converted, msg)
    return converted


def _append_tool_result_messages(converted: list[dict[str, Any]], msg: ChatMessage) -> None:
    assert not isinstance(msg.content, str)
    tool_results = [b for b in msg.content if isinstance(b, ToolResultBlock)]
    if not tool_results:
        entry: dict[str, Any] = {'role': 'tool', 'content': blocks_to_text(msg.content)}
        if 'call_id' in msg.metadata:
            entry['tool_call_id'] = str(msg.metadata['call_id'])
        if msg.name:
            entry['name'] = msg.name
        converted.append(entry)
        return
    for tr in tool_results:
        converted.append(
            {
                'role': 'tool',
                'tool_call_id': tr.call_id,
                'name': tr.name,
                'content': blocks_to_text(tr.content),
            }
        )


def _append_structured_chat_message(converted: list[dict[str, Any]], msg: ChatMessage) -> None:
    assert not isinstance(msg.content, str)
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    thinking_parts: list[str] = []
    for block in msg.content:
        if isinstance(block, TextBlock):
            text_parts.append(block.text)
        elif isinstance(block, ThinkingBlock):
            thinking_parts.append(block.thinking)
        elif isinstance(block, ToolCallBlock):
            tool_calls.append(
                {
                    'id': block.call_id,
                    'type': 'function',
                    'function': {
                        'name': block.name,
                        'arguments': deterministic_dumps(dict(block.arguments)),
                    },
                }
            )
    joined_text = '\n'.join(part for part in text_parts if part)
    entry: dict[str, Any] = {
        'role': msg.role,
        'content': joined_text if (joined_text or not tool_calls) else None,
    }
    if msg.name:
        entry['name'] = msg.name
    if tool_calls:
        entry['tool_calls'] = tool_calls
    if thinking_parts and msg.metadata.get('include_thinking_wire'):
        entry['reasoning_content'] = '\n'.join(thinking_parts)
    converted.append(entry)


def _convert_responses_input(messages: Sequence[ChatMessage]) -> tuple[str | None, list[dict[str, Any]]]:
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role in ('system', 'developer'):
            text = blocks_to_text(msg.content)
            if text:
                instructions.append(text)
            continue
        if isinstance(msg.content, str):
            items.append({'role': msg.role, 'content': msg.content})
            continue
        for block in msg.content:
            if isinstance(block, TextBlock):
                items.append({'role': msg.role, 'content': block.text})
            elif isinstance(block, ToolCallBlock):
                items.append(
                    {
                        'type': 'function_call',
                        'call_id': block.call_id,
                        'name': block.name,
                        'arguments': deterministic_dumps(dict(block.arguments)),
                    }
                )
            elif isinstance(block, ToolResultBlock):
                items.append(
                    {
                        'type': 'function_call_output',
                        'call_id': block.call_id,
                        'output': blocks_to_text(block.content),
                    }
                )
    joined = '\n\n'.join(instructions) if instructions else None
    return joined, items


def _wrap_openai_error(exc: BaseException) -> ModelProviderError:
    if isinstance(exc, ModelProviderError):
        return exc
    status_code = getattr(exc, 'status_code', None)
    code = getattr(exc, 'code', None)
    overflow = is_context_overflow_error(exc)
    transient = is_transient_model_error(exc)
    return ModelProviderError(
        str(exc),
        status_code=status_code if isinstance(status_code, int) else None,
        code=str(code) if code is not None else None,
        is_transient=transient,
        is_context_overflow=overflow,
        provider='openai',
    )


def _extract_usage(raw_usage: Any) -> ModelUsage | None:
    if raw_usage is None:
        return None
    if isinstance(raw_usage, Mapping):
        in_tok = int(raw_usage.get('prompt_tokens', raw_usage.get('input_tokens', 0)) or 0)
        out_tok = int(raw_usage.get('completion_tokens', raw_usage.get('output_tokens', 0)) or 0)
        tot_tok = int(raw_usage.get('total_tokens', in_tok + out_tok) or 0)
        return ModelUsage(input_tokens=in_tok, output_tokens=out_tok, total_tokens=tot_tok)
    in_tok = int(getattr(raw_usage, 'prompt_tokens', getattr(raw_usage, 'input_tokens', 0)) or 0)
    out_tok = int(getattr(raw_usage, 'completion_tokens', getattr(raw_usage, 'output_tokens', 0)) or 0)
    tot_tok = int(getattr(raw_usage, 'total_tokens', in_tok + out_tok) or 0)
    return ModelUsage(input_tokens=in_tok, output_tokens=out_tok, total_tokens=tot_tok)


def _flush_pending_tool_calls(pending: dict[int, dict[str, str]]) -> list[ModelStreamChunk]:
    chunks: list[ModelStreamChunk] = []
    for idx in sorted(pending):
        entry = pending[idx]
        if not entry.get('name'):
            continue
        call_id = entry.get('id') or f'call_{idx}'
        args = _parse_tool_arguments(entry.get('arguments', ''))
        chunks.append(ModelStreamChunk(tool_call=ToolCallBlock(call_id=call_id, name=entry['name'], arguments=args)))
    pending.clear()
    return chunks


class OpenAIModelService(ModelService):
    """OpenAI-compatible ModelService supporting deterministic wire JSON and streaming."""

    def __init__(
        self,
        config: OpenAIModelConfig | None = None,
        *,
        client: Any = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or OpenAIModelConfig()
        assert_not_ollama(model=self.config.default_model, base_url=self.config.base_url, provider='openai')
        self._client = client
        self._http_client = http_client
        self._owns_http_client = False

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=self.config.timeout_s)
            self._owns_http_client = True
        self._client = AsyncOpenAI(
            api_key=self.config.api_key or 'missing-api-key',
            base_url=self.config.base_url,
            organization=self.config.organization,
            timeout=self.config.timeout_s,
            http_client=self._http_client,
        )
        return self._client

    async def close(self) -> None:
        """Close owned HTTP client resources."""
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def _build_wire_payload(self, request: ModelRequest) -> dict[str, Any]:
        model_name = request.model or self.config.default_model
        assert_not_ollama(model=model_name, base_url=self.config.base_url, provider='openai')
        wire_format = request.metadata.get('wire_format', self.config.wire_format)
        if wire_format == 'responses':
            return self._build_responses_payload(request, model_name)
        return self._build_chat_payload(request, model_name)

    def _build_chat_payload(self, request: ModelRequest, model_name: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'model': model_name,
            'messages': _convert_chat_messages(request.messages),
            'stream': True,
        }
        if self.config.include_usage:
            payload['stream_options'] = {'include_usage': True}
        if request.tools:
            payload['tools'] = [{'type': 'function', 'function': normalize_tool_schema(t)} for t in request.tools]
        if request.temperature is not None:
            payload['temperature'] = request.temperature
        if request.max_tokens is not None:
            payload['max_tokens'] = request.max_tokens
        return payload

    def _build_responses_payload(self, request: ModelRequest, model_name: str) -> dict[str, Any]:
        instructions, items = _convert_responses_input(request.messages)
        payload: dict[str, Any] = {
            'model': model_name,
            'input': items,
            'stream': True,
        }
        if instructions:
            payload['instructions'] = instructions
        if request.tools:
            payload['tools'] = [{'type': 'function', **normalize_tool_schema(t)} for t in request.tools]
        if request.temperature is not None:
            payload['temperature'] = request.temperature
        if request.max_tokens is not None:
            payload['max_output_tokens'] = request.max_tokens
        return payload

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        """Serialize request into exact wire JSON and measure char/byte/token budgets."""
        payload = self._build_wire_payload(request)
        body_json = deterministic_dumps(payload)
        return SerializedRequest(
            body_json=body_json,
            char_count=len(body_json),
            byte_count=len(body_json.encode('utf-8')),
            estimated_tokens=estimate_tokens(body_json, model=str(payload['model'])),
        )

    def count_tokens(
        self,
        content: str | Sequence[ChatMessage],
        *,
        model: str | None = None,
    ) -> int:
        """Estimate model tokens independently from character and byte counts."""
        effective_model = model or self.config.default_model
        assert_not_ollama(model=effective_model, base_url=self.config.base_url, provider='openai')
        return count_content_tokens(content, model=effective_model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        """Stream normalized content and tool-call chunks from OpenAI Chat or Responses API."""
        payload = self._build_wire_payload(request)
        wire_format = request.metadata.get('wire_format', self.config.wire_format)
        client = self._ensure_client()
        if wire_format == 'responses':
            async for chunk in self._stream_responses(client, payload):
                yield chunk
            return
        async for chunk in self._stream_chat(client, payload):
            yield chunk

    async def _stream_chat(self, client: Any, payload: dict[str, Any]) -> AsyncIterator[ModelStreamChunk]:
        pending_tools: dict[int, dict[str, str]] = {}
        try:
            response_stream = await client.chat.completions.create(**payload)
            async for event in response_stream:
                for chunk in self._handle_chat_event(event, pending_tools):
                    yield chunk
        except Exception as exc:
            raise _wrap_openai_error(exc) from exc

        for tool_chunk in _flush_pending_tool_calls(pending_tools):
            yield tool_chunk

    def _handle_chat_event(
        self, event: Any, pending_tools: dict[int, dict[str, str]]
    ) -> list[ModelStreamChunk]:
        emitted: list[ModelStreamChunk] = []
        usage = _extract_usage(getattr(event, 'usage', None))
        choices = getattr(event, 'choices', None) or ()
        if not choices:
            if usage is not None:
                emitted.append(ModelStreamChunk(usage=usage))
            return emitted

        choice = choices[0]
        delta = getattr(choice, 'delta', None)
        if delta is not None:
            _collect_chat_delta(delta, pending_tools, emitted)

        finish_reason = getattr(choice, 'finish_reason', None)
        if finish_reason is not None:
            emitted.extend(_flush_pending_tool_calls(pending_tools))
            emitted.append(ModelStreamChunk(finish_reason=str(finish_reason), usage=usage))
        elif usage is not None:
            emitted.append(ModelStreamChunk(usage=usage))
        return emitted

    async def _stream_responses(self, client: Any, payload: dict[str, Any]) -> AsyncIterator[ModelStreamChunk]:
        active_calls: dict[str, dict[str, str]] = {}
        try:
            response_stream = await client.responses.create(**payload)
            async for event in response_stream:
                for chunk in self._handle_responses_event(event, active_calls):
                    yield chunk
        except Exception as exc:
            raise _wrap_openai_error(exc) from exc

    def _handle_responses_event(
        self, event: Any, active_calls: dict[str, dict[str, str]]
    ) -> list[ModelStreamChunk]:
        etype = getattr(event, 'type', '')
        if etype == 'response.output_text.delta':
            return [ModelStreamChunk(delta_text=str(getattr(event, 'delta', '') or ''))]
        if etype in ('response.reasoning.delta', 'response.reasoning_summary_text.delta'):
            return [ModelStreamChunk(delta_thinking=str(getattr(event, 'delta', '') or ''))]
        if etype == 'response.output_item.added':
            return _handle_responses_item_added(event, active_calls)
        if etype == 'response.function_call_arguments.delta':
            item_id = str(getattr(event, 'item_id', '') or '')
            if item_id in active_calls:
                active_calls[item_id]['arguments'] += str(getattr(event, 'delta', '') or '')
            return []
        if etype == 'response.output_item.done':
            return _handle_responses_item_done(event, active_calls)
        if etype == 'response.completed':
            resp = getattr(event, 'response', None)
            usage = _extract_usage(getattr(resp, 'usage', None))
            return [ModelStreamChunk(finish_reason='stop', usage=usage)]
        return []


def _collect_chat_delta(
    delta: Any, pending_tools: dict[int, dict[str, str]], emitted: list[ModelStreamChunk]
) -> None:
    thinking = getattr(delta, 'reasoning_content', None) or getattr(delta, 'reasoning', None)
    if thinking:
        emitted.append(ModelStreamChunk(delta_thinking=str(thinking)))
    text = getattr(delta, 'content', None)
    if text:
        emitted.append(ModelStreamChunk(delta_text=str(text)))
    for tc in getattr(delta, 'tool_calls', None) or ():
        idx = int(getattr(tc, 'index', 0) or 0)
        slot = pending_tools.setdefault(idx, {'id': '', 'name': '', 'arguments': ''})
        if getattr(tc, 'id', None):
            slot['id'] = str(tc.id)
        fn = getattr(tc, 'function', None)
        if fn is not None:
            if getattr(fn, 'name', None):
                slot['name'] += str(fn.name)
            if getattr(fn, 'arguments', None):
                slot['arguments'] += str(fn.arguments)


def _handle_responses_item_added(
    event: Any, active_calls: dict[str, dict[str, str]]
) -> list[ModelStreamChunk]:
    item = getattr(event, 'item', None)
    if getattr(item, 'type', None) == 'function_call':
        item_id = str(getattr(item, 'id', '') or '')
        active_calls[item_id] = {
            'call_id': str(getattr(item, 'call_id', None) or item_id),
            'name': str(getattr(item, 'name', '') or ''),
            'arguments': str(getattr(item, 'arguments', '') or ''),
        }
    return []


def _handle_responses_item_done(
    event: Any, active_calls: dict[str, dict[str, str]]
) -> list[ModelStreamChunk]:
    item = getattr(event, 'item', None)
    if getattr(item, 'type', None) != 'function_call':
        return []
    item_id = str(getattr(item, 'id', '') or '')
    entry = active_calls.pop(item_id, None) or {
        'call_id': str(getattr(item, 'call_id', None) or item_id),
        'name': str(getattr(item, 'name', '') or ''),
        'arguments': str(getattr(item, 'arguments', '') or ''),
    }
    raw_args = str(getattr(item, 'arguments', None) or entry.get('arguments', ''))
    return [
        ModelStreamChunk(
            tool_call=ToolCallBlock(
                call_id=entry['call_id'],
                name=entry['name'],
                arguments=_parse_tool_arguments(raw_args),
            )
        )
    ]


class OpenAIModelPlugin:
    """Plugin mounting OpenAIModelService onto Context under MODEL_SERVICE."""

    name: str = 'model-openai'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount OpenAIModelService and register MODEL_SERVICE."""
        resolved = _resolve_config(config)
        service = OpenAIModelService(resolved)
        ctx.scope.effect(service.close)
        ctx.provide(MODEL_SERVICE, service)


assert isinstance(OpenAIModelService(), ModelService)
