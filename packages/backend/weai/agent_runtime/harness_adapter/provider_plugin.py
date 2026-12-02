"""ModelService adapter wrapping WeAI's ProviderGateway, ContextManager, and RequestBudgetManager."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from harness.plugins.models import blocks_to_text, deterministic_dumps, normalize_tool_schema
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.types import ChatMessage, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock

from weai.model_routing.provider_errors import ProviderPayloadTooLarge
from weai.utils.json_codec import JSONCodec

from ..context import ContextManager, PreparedContext
from ..context_budget import estimate_tokens, validate_context_budget
from ..gateway import ProviderGateway
from ..request_budget import (
    DEFAULT_MAX_JSON_BYTES,
    DEFAULT_MAX_JSON_CHARS,
    DEFAULT_MAX_PREPARATION_CHARS,
    RequestBudgetExceeded,
    RequestBudgetLimits,
    RequestBudgetManager,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

log = logging.getLogger(__name__)

StreamFn = Callable[
    [PreparedContext, ModelRequest],
    AsyncIterator[ModelStreamChunk] | Awaitable[Sequence[ModelStreamChunk]],
]


@dataclass(frozen=True, slots=True)
class ProviderGatewayConfig:
    """Configuration for WeAIProviderGatewayPlugin."""

    base_url: str = 'https://api.openai.com/v1'
    api_key: str = ''
    max_prep_chars: int = DEFAULT_MAX_PREPARATION_CHARS
    max_wire_chars: int = DEFAULT_MAX_JSON_CHARS
    max_wire_bytes: int = DEFAULT_MAX_JSON_BYTES
    capability_overrides: Mapping[str, Any] | None = None
    stream_fn: StreamFn | None = None
    http_session: Any | None = None
    gateway: ProviderGateway | None = None

    def __post_init__(self) -> None:
        _assert_not_ollama(base_url=self.base_url)
        object.__setattr__(self, 'max_prep_chars', min(int(self.max_prep_chars), DEFAULT_MAX_PREPARATION_CHARS))
        object.__setattr__(self, 'max_wire_chars', min(int(self.max_wire_chars), DEFAULT_MAX_JSON_CHARS))
        object.__setattr__(self, 'max_wire_bytes', min(int(self.max_wire_bytes), DEFAULT_MAX_JSON_BYTES))


def _assert_not_ollama(*, model: str | None = None, base_url: str | None = None) -> None:
    for label, value in (('model', model), ('base_url', base_url)):
        if not value:
            continue
        lowered = value.strip().lower()
        if 'ollama' in lowered or ':11434' in lowered:
            raise ValueError(f'Forbidden Ollama {label} {value!r}: Ollama is outside the WeAI target')


def _convert_message(msg: ChatMessage) -> list[dict[str, Any]]:
    if isinstance(msg.content, str):
        entry: dict[str, Any] = {'role': msg.role, 'content': msg.content}
        if msg.name:
            entry['name'] = msg.name
        if msg.role == 'tool' and 'call_id' in msg.metadata:
            entry['tool_call_id'] = str(msg.metadata['call_id'])
        return [entry]
    if msg.role == 'tool':
        results = [block for block in msg.content if isinstance(block, ToolResultBlock)]
        if not results:
            entry = {'role': 'tool', 'content': blocks_to_text(msg.content)}
            if 'call_id' in msg.metadata:
                entry['tool_call_id'] = str(msg.metadata['call_id'])
            return [entry]
        return [
            {
                'role': 'tool',
                'tool_call_id': item.call_id,
                'name': item.name,
                'content': blocks_to_text(item.content),
            }
            for item in results
        ]
    return [_convert_structured_message(msg)]


def _convert_structured_message(msg: ChatMessage) -> dict[str, Any]:
    assert not isinstance(msg.content, str)
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in msg.content:
        if isinstance(block, TextBlock):
            texts.append(block.text)
        elif isinstance(block, ThinkingBlock):
            texts.append(block.thinking)
        elif isinstance(block, ToolCallBlock):
            tool_calls.append(
                {
                    'id': block.call_id,
                    'type': 'function',
                    'function': {'name': block.name, 'arguments': deterministic_dumps(dict(block.arguments))},
                }
            )
    joined = '\n'.join(part for part in texts if part)
    entry: dict[str, Any] = {'role': msg.role, 'content': joined if (joined or not tool_calls) else None}
    if msg.name:
        entry['name'] = msg.name
    if tool_calls:
        entry['tool_calls'] = tool_calls
    return entry


def _build_wire_payload(request: ModelRequest) -> dict[str, Any]:
    _assert_not_ollama(model=request.model)
    messages: list[dict[str, Any]] = []
    for msg in request.messages:
        messages.extend(_convert_message(msg))
    payload: dict[str, Any] = {'model': request.model, 'messages': messages, 'stream': True}
    if request.tools:
        payload['tools'] = [{'type': 'function', 'function': normalize_tool_schema(t)} for t in request.tools]
    if request.temperature is not None:
        payload['temperature'] = request.temperature
    if request.max_tokens is not None:
        payload['max_tokens'] = request.max_tokens
    return payload


class _HttpxGatewaySession:
    """Thin session adapter allowing ProviderGateway.send to use httpx.AsyncClient."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def request(self, *, method: str, url: str, data: str, **kwargs: Any) -> httpx.Response:
        headers = {'Content-Type': 'application/json', **dict(kwargs.pop('headers', {}) or {})}
        if self._api_key:
            headers.setdefault('Authorization', f'Bearer {self._api_key}')
        async with httpx.AsyncClient(timeout=kwargs.pop('timeout', 60.0)) as client:
            return await client.request(method, url, content=data, headers=headers, **kwargs)


class WeAIProviderGatewayModelService(ModelService):
    """ModelService wrapping ProviderGateway, ContextManager, and RequestBudgetManager."""

    def __init__(self, config: ProviderGatewayConfig | None = None) -> None:
        self.config = config or ProviderGatewayConfig()
        limits = RequestBudgetLimits(
            max_json_chars=self.config.max_wire_chars,
            max_preparation_chars=self.config.max_prep_chars,
            max_json_bytes=self.config.max_wire_bytes,
        )
        self.request_budget = RequestBudgetManager(limits)
        self.gateway = self.config.gateway or ProviderGateway(
            context_manager=ContextManager(request_budget=self.request_budget)
        )

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        """Serialize ModelRequest into exact wire JSON and measure char/byte/token budgets."""
        payload = _build_wire_payload(request)
        wire_body = JSONCodec.dumps(payload)
        size_metrics = self.request_budget.measure(wire_body)
        tokens = estimate_tokens(wire_body, request.model)
        return SerializedRequest(
            body_json=wire_body,
            char_count=size_metrics['serialized_chars'],
            byte_count=size_metrics['serialized_bytes'],
            estimated_tokens=tokens,
        )

    def count_tokens(
        self,
        content: str | Sequence[ChatMessage],
        *,
        model: str | None = None,
    ) -> int:
        """Estimate model tokens independently from character and byte counts."""
        model_name = model or ''
        if isinstance(content, str):
            return estimate_tokens(content, model_name)
        total = 0
        for msg in content:
            total += 4
            if msg.name:
                total += estimate_tokens(msg.name, model_name)
            total += estimate_tokens(blocks_to_text(msg.content), model_name)
        return total

    def prepare_and_validate(self, request: ModelRequest) -> PreparedContext:
        """Prepare, compact complete older turns if needed, and enforce 95k/100k/380kB + token budgets."""
        payload = _build_wire_payload(request)
        overrides = dict(self.config.capability_overrides) if self.config.capability_overrides else None
        prepared = self.gateway.prepare(payload, self.config.base_url, overrides)
        self.request_budget.validate(prepared.wire_body)
        if len(prepared.wire_body) > self.request_budget.limits.preparation_limit_chars:
            raise ProviderPayloadTooLarge(
                {
                    'code': 'request_preparation_char_limit_exceeded',
                    'message': 'Prepared model request exceeds the 95,000-character preparation limit.',
                    'limit_chars': self.request_budget.limits.preparation_limit_chars,
                    'serialized_chars': len(prepared.wire_body),
                }
            )
        validate_context_budget(prepared.wire_body, prepared.payload, self.config.base_url, overrides)
        return prepared

    def validate_serialized(self, serialized: SerializedRequest, model: str) -> None:
        """Enforce hard wire char/byte/prep/token ceilings on an already-serialized request."""
        _assert_not_ollama(model=model, base_url=self.config.base_url)
        self.request_budget.validate(serialized.body_json)
        if serialized.char_count > self.request_budget.limits.preparation_limit_chars:
            raise ProviderPayloadTooLarge(
                {
                    'code': 'request_preparation_char_limit_exceeded',
                    'message': 'Prepared model request exceeds the 95,000-character preparation limit.',
                    'limit_chars': self.request_budget.limits.preparation_limit_chars,
                    'serialized_chars': serialized.char_count,
                }
            )
        overrides = dict(self.config.capability_overrides) if self.config.capability_overrides else None
        payload = JSONCodec.loads(serialized.body_json)
        if isinstance(payload, dict):
            validate_context_budget(serialized.body_json, payload, self.config.base_url, overrides)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        """Validate budgets via ProviderGateway.prepare before dispatching outbound provider call."""
        prepared = self.prepare_and_validate(request)
        if self.config.stream_fn is not None:
            outcome = self.config.stream_fn(prepared, request)
            if hasattr(outcome, '__aiter__'):
                async for chunk in outcome:  # type: ignore[union-attr]
                    yield chunk
                return
            chunks = await outcome  # type: ignore[misc]
            for chunk in chunks:
                yield chunk
            return

        endpoint = f'{self.config.base_url.rstrip("/")}/chat/completions'
        session = self.config.http_session or _HttpxGatewaySession(self.config.api_key)
        response = await self.gateway.send(session, 'POST', endpoint, prepared)
        async for chunk in _parse_gateway_response(response):
            yield chunk


async def _parse_gateway_response(response: Any) -> AsyncIterator[ModelStreamChunk]:
    status = getattr(response, 'status_code', getattr(response, 'status', 200))
    if isinstance(status, int) and status >= 400:
        body = getattr(response, 'text', '')
        raise RuntimeError(f'Provider request failed ({status}): {body[:500]}')
    if hasattr(response, 'aiter_lines'):
        pending_tools: dict[int, dict[str, str]] = {}
        async for line in response.aiter_lines():
            for chunk in _parse_sse_line(line, pending_tools):
                yield chunk
        for chunk in _flush_tools(pending_tools):
            yield chunk
        return
    data = response.json() if hasattr(response, 'json') else {}
    for chunk in _parse_json_completion(data):
        yield chunk


def _accumulate_tool_deltas(delta: Mapping[str, Any], pending_tools: dict[int, dict[str, str]]) -> None:
    for tc in delta.get('tool_calls') or ():
        idx = int(tc.get('index', 0))
        bucket = pending_tools.setdefault(idx, {'id': '', 'name': '', 'arguments': ''})
        if tc.get('id'):
            bucket['id'] = str(tc['id'])
        fn = tc.get('function') or {}
        if fn.get('name'):
            bucket['name'] = str(fn['name'])
        if fn.get('arguments'):
            bucket['arguments'] += str(fn['arguments'])


def _parse_sse_line(line: str, pending_tools: dict[int, dict[str, str]]) -> list[ModelStreamChunk]:
    stripped = line.strip()
    if not stripped.startswith('data:'):
        return []
    raw = stripped[5:].strip()
    if not raw:
        return []
    if raw == '[DONE]':
        return _flush_tools(pending_tools)
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        return []
    usage = _extract_usage(event.get('usage'))
    choices = event.get('choices') or []
    if not choices:
        return [ModelStreamChunk(usage=usage)] if usage is not None else []
    choice = choices[0]
    delta = choice.get('delta') or {}
    chunks: list[ModelStreamChunk] = []
    if delta.get('reasoning_content'):
        chunks.append(ModelStreamChunk(delta_thinking=str(delta['reasoning_content'])))
    if delta.get('content'):
        chunks.append(ModelStreamChunk(delta_text=str(delta['content'])))
    _accumulate_tool_deltas(delta, pending_tools)
    finish_reason = choice.get('finish_reason')
    if finish_reason:
        chunks.extend(_flush_tools(pending_tools))
        chunks.append(ModelStreamChunk(finish_reason=str(finish_reason), usage=usage))
    elif usage is not None:
        chunks.append(ModelStreamChunk(usage=usage))
    return chunks


def _flush_tools(pending_tools: dict[int, dict[str, str]]) -> list[ModelStreamChunk]:
    chunks: list[ModelStreamChunk] = []
    for idx in sorted(pending_tools):
        item = pending_tools[idx]
        if not item['name']:
            continue
        raw_args = item['arguments'].strip()
        try:
            args = json.loads(raw_args) if raw_args else {}
        except json.JSONDecodeError:
            args = {'_raw_arguments': item['arguments']}
        if not isinstance(args, dict):
            args = {'_value': args}
        call = ToolCallBlock(call_id=item['id'] or f'call_{idx}', name=item['name'], arguments=args)
        chunks.append(ModelStreamChunk(tool_call=call))
    pending_tools.clear()
    return chunks


def _parse_json_completion(data: Mapping[str, Any]) -> list[ModelStreamChunk]:
    chunks: list[ModelStreamChunk] = []
    choices = data.get('choices') or []
    if choices:
        msg = choices[0].get('message') or {}
        if msg.get('reasoning_content'):
            chunks.append(ModelStreamChunk(delta_thinking=str(msg['reasoning_content'])))
        if msg.get('content'):
            chunks.append(ModelStreamChunk(delta_text=str(msg['content'])))
        for idx, tc in enumerate(msg.get('tool_calls') or []):
            fn = tc.get('function') or {}
            raw_args = fn.get('arguments') or '{}'
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            chunks.append(
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id=str(tc.get('id') or f'call_{idx}'),
                        name=str(fn.get('name', '')),
                        arguments=args if isinstance(args, dict) else {'_value': args},
                    )
                )
            )
        chunks.append(
            ModelStreamChunk(
                finish_reason=choices[0].get('finish_reason') or 'stop',
                usage=_extract_usage(data.get('usage')),
            )
        )
    return chunks


def _extract_usage(raw: Any) -> ModelUsage | None:
    if not isinstance(raw, Mapping):
        return None
    in_tok = int(raw.get('prompt_tokens', raw.get('input_tokens', 0)) or 0)
    out_tok = int(raw.get('completion_tokens', raw.get('output_tokens', 0)) or 0)
    tot_tok = int(raw.get('total_tokens', in_tok + out_tok) or 0)
    return ModelUsage(input_tokens=in_tok, output_tokens=out_tok, total_tokens=tot_tok)


def _resolve_config(config: Any) -> ProviderGatewayConfig:
    if config is None:
        return ProviderGatewayConfig()
    if isinstance(config, ProviderGatewayConfig):
        return config
    if isinstance(config, Mapping):
        return ProviderGatewayConfig(
            base_url=str(config.get('base_url', 'https://api.openai.com/v1')),
            api_key=str(config.get('api_key', '')),
            max_prep_chars=int(config.get('max_prep_chars', DEFAULT_MAX_PREPARATION_CHARS)),
            max_wire_chars=int(config.get('max_wire_chars', DEFAULT_MAX_JSON_CHARS)),
            max_wire_bytes=int(config.get('max_wire_bytes', DEFAULT_MAX_JSON_BYTES)),
            capability_overrides=config.get('capability_overrides'),
            stream_fn=config.get('stream_fn'),
            http_session=config.get('http_session'),
            gateway=config.get('gateway'),
        )
    raise TypeError(f'Unsupported WeAIProviderGatewayPlugin config: {type(config).__name__}')


def _merge_provider_config(default: ProviderGatewayConfig | None, override: Any) -> ProviderGatewayConfig:
    if isinstance(override, ProviderGatewayConfig):
        return override
    if default is None:
        return _resolve_config(override)
    base: dict[str, Any] = {
        'base_url': default.base_url,
        'api_key': default.api_key,
        'max_prep_chars': default.max_prep_chars,
        'max_wire_chars': default.max_wire_chars,
        'max_wire_bytes': default.max_wire_bytes,
        'capability_overrides': default.capability_overrides,
        'stream_fn': default.stream_fn,
        'http_session': default.http_session,
        'gateway': default.gateway,
    }
    if isinstance(override, Mapping):
        base.update(override)
    elif override is not None:
        return _resolve_config(override)
    return _resolve_config(base)


class WeAIProviderGatewayPlugin:
    """Plugin providing MODEL_SERVICE wrapped with ProviderGateway + RequestBudgetManager."""

    name: str = 'weai-provider-gateway'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(self, config: ProviderGatewayConfig | Mapping[str, Any] | None = None) -> None:
        self._default_config = _resolve_config(config) if config is not None else None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAIProviderGatewayModelService under MODEL_SERVICE and enforce model/pre-send."""
        resolved = _merge_provider_config(self._default_config, config)
        service = WeAIProviderGatewayModelService(resolved)
        ctx.provide(MODEL_SERVICE, service)

        async def _pre_send_guard(payload: Any, nxt: Callable[[Any], Awaitable[Any]]) -> Any:
            if isinstance(payload, Mapping) and isinstance(payload.get('serialized'), SerializedRequest):
                req = payload.get('request')
                model = str(getattr(req, 'model', payload.get('model', '')) or '')
                try:
                    service.validate_serialized(payload['serialized'], model)
                except (RequestBudgetExceeded, ProviderPayloadTooLarge):
                    if isinstance(req, ModelRequest):
                        prepared = service.prepare_and_validate(req)
                        updated = dict(payload)
                        updated['serialized'] = SerializedRequest(
                            body_json=prepared.wire_body,
                            char_count=len(prepared.wire_body),
                            byte_count=len(prepared.wire_body.encode('utf-8')),
                            estimated_tokens=int(prepared.metrics.get('estimated_input_tokens', 0)),
                        )
                        return await nxt(updated)
                    raise
            return await nxt(payload)

        ctx.events.on('model/pre-send', _pre_send_guard, priority=-50)


assert isinstance(WeAIProviderGatewayModelService(), ModelService)
