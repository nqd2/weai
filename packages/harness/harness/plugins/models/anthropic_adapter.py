"""Anthropic Messages ModelService adapter with thinking and tool_use streaming."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from anthropic import AsyncAnthropic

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


@dataclass(frozen=True, slots=True)
class AnthropicModelConfig:
    """Configuration for AnthropicModelPlugin."""

    api_key: str = ''
    base_url: str | None = None
    default_model: str = 'claude-sonnet-4-20250514'
    default_max_tokens: int = 4096
    timeout_s: float = 60.0


def _resolve_config(config: Any) -> AnthropicModelConfig:
    if config is None:
        resolved = AnthropicModelConfig()
    elif isinstance(config, AnthropicModelConfig):
        resolved = config
    elif isinstance(config, Mapping):
        resolved = AnthropicModelConfig(
            api_key=str(config.get('api_key', '')),
            base_url=config.get('base_url'),
            default_model=str(config.get('default_model', 'claude-sonnet-4-20250514')),
            default_max_tokens=int(config.get('default_max_tokens', 4096)),
            timeout_s=float(config.get('timeout_s', 60.0)),
        )
    else:
        raise TypeError(f'Unsupported AnthropicModelPlugin config: {type(config).__name__}')
    if resolved.default_max_tokens < 1:
        raise ValueError('default_max_tokens must be >= 1')
    assert_not_ollama(model=resolved.default_model, base_url=resolved.base_url, provider='anthropic')
    return resolved


def _parse_tool_input(raw_json: str) -> dict[str, Any]:
    stripped = raw_json.strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
        return {'_value': parsed}
    except json.JSONDecodeError:
        return {'_raw_arguments': raw_json}


def _convert_block(block: Any) -> dict[str, Any] | None:
    if isinstance(block, TextBlock):
        return {'type': 'text', 'text': block.text}
    if isinstance(block, ThinkingBlock):
        item: dict[str, Any] = {'type': 'thinking', 'thinking': block.thinking}
        if block.signature:
            item['signature'] = block.signature
        return item
    if isinstance(block, ToolCallBlock):
        return {
            'type': 'tool_use',
            'id': block.call_id,
            'name': block.name,
            'input': dict(block.arguments),
        }
    if isinstance(block, ToolResultBlock):
        return {
            'type': 'tool_result',
            'tool_use_id': block.call_id,
            'content': blocks_to_text(block.content),
            'is_error': block.is_error,
        }
    return None


def _append_or_merge_message(
    converted: list[dict[str, Any]],
    role: str,
    content_blocks: list[dict[str, Any]],
) -> None:
    if not content_blocks:
        return
    if converted and converted[-1]['role'] == role and isinstance(converted[-1]['content'], list):
        converted[-1]['content'].extend(content_blocks)
        return
    converted.append({'role': role, 'content': content_blocks})


def _convert_anthropic_messages(messages: Sequence[ChatMessage]) -> tuple[str | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role in ('system', 'developer'):
            text = blocks_to_text(msg.content)
            if text:
                system_parts.append(text)
            continue

        target_role = 'user' if msg.role == 'tool' else msg.role
        if isinstance(msg.content, str):
            if msg.role == 'tool' and 'call_id' in msg.metadata:
                blocks = [
                    {
                        'type': 'tool_result',
                        'tool_use_id': str(msg.metadata['call_id']),
                        'content': msg.content,
                        'is_error': bool(msg.metadata.get('is_error', False)),
                    }
                ]
            else:
                blocks = [{'type': 'text', 'text': msg.content}]
            _append_or_merge_message(converted, target_role, blocks)
            continue

        blocks = [item for item in (_convert_block(b) for b in msg.content) if item is not None]
        _append_or_merge_message(converted, target_role, blocks)

    system_text = '\n\n'.join(system_parts) if system_parts else None
    return system_text, converted


def _wrap_anthropic_error(exc: BaseException) -> ModelProviderError:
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
        provider='anthropic',
    )


@dataclass
class _StreamState:
    input_tokens: int = 0
    output_tokens: int = 0
    blocks: dict[int, dict[str, Any]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.blocks is None:
            self.blocks = {}


class AnthropicModelService(ModelService):
    """Anthropic Messages ModelService supporting thinking, tool_use, and wire budgeting."""

    def __init__(
        self,
        config: AnthropicModelConfig | None = None,
        *,
        client: Any = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or AnthropicModelConfig()
        assert_not_ollama(model=self.config.default_model, base_url=self.config.base_url, provider='anthropic')
        self._client = client
        self._http_client = http_client
        self._owns_http_client = False

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=self.config.timeout_s)
            self._owns_http_client = True
        kwargs: dict[str, Any] = {
            'api_key': self.config.api_key or 'missing-api-key',
            'timeout': self.config.timeout_s,
            'http_client': self._http_client,
        }
        if self.config.base_url is not None:
            kwargs['base_url'] = self.config.base_url
        self._client = AsyncAnthropic(**kwargs)
        return self._client

    async def close(self) -> None:
        """Close owned HTTP client resources."""
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def _build_wire_payload(self, request: ModelRequest) -> dict[str, Any]:
        model_name = request.model or self.config.default_model
        assert_not_ollama(model=model_name, base_url=self.config.base_url, provider='anthropic')
        system_text, messages = _convert_anthropic_messages(request.messages)
        payload: dict[str, Any] = {
            'model': model_name,
            'messages': messages,
            'max_tokens': request.max_tokens or self.config.default_max_tokens,
            'stream': True,
        }
        if system_text:
            payload['system'] = system_text
        if request.tools:
            payload['tools'] = [
                {
                    'name': schema['name'],
                    'description': schema['description'],
                    'input_schema': schema['parameters'],
                }
                for schema in (normalize_tool_schema(tool) for tool in request.tools)
            ]
        if request.temperature is not None:
            payload['temperature'] = request.temperature
        if 'thinking' in request.metadata and isinstance(request.metadata['thinking'], Mapping):
            payload['thinking'] = dict(request.metadata['thinking'])
        return payload

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        """Serialize request into exact Anthropic wire JSON and measure budgets."""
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
        assert_not_ollama(model=effective_model, base_url=self.config.base_url, provider='anthropic')
        return count_content_tokens(content, model=effective_model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        """Stream normalized text, thinking, and tool_use chunks from Anthropic."""
        payload = self._build_wire_payload(request)
        client = self._ensure_client()
        state = _StreamState()
        try:
            response_stream = await client.messages.create(**payload)
            async for event in response_stream:
                for chunk in self._handle_event(event, state):
                    yield chunk
        except Exception as exc:
            raise _wrap_anthropic_error(exc) from exc

    def _handle_event(self, event: Any, state: _StreamState) -> list[ModelStreamChunk]:
        etype = getattr(event, 'type', '')
        if etype == 'message_start':
            msg = getattr(event, 'message', None)
            usage = getattr(msg, 'usage', None)
            if usage is not None:
                state.input_tokens = int(getattr(usage, 'input_tokens', 0) or 0)
            return []
        if etype == 'content_block_start':
            return _handle_block_start(event, state)
        if etype == 'content_block_delta':
            return _handle_block_delta(event, state)
        if etype == 'content_block_stop':
            return _handle_block_stop(event, state)
        if etype == 'message_delta':
            return _handle_message_delta(event, state)
        return []


def _handle_block_start(event: Any, state: _StreamState) -> list[ModelStreamChunk]:
    idx = int(getattr(event, 'index', 0) or 0)
    block = getattr(event, 'content_block', None)
    if block is None:
        return []
    btype = getattr(block, 'type', '')
    if btype == 'tool_use':
        initial_input = getattr(block, 'input', None)
        initial_json = (
            deterministic_dumps(dict(initial_input))
            if isinstance(initial_input, Mapping) and initial_input
            else ''
        )
        state.blocks[idx] = {
            'type': 'tool_use',
            'id': str(getattr(block, 'id', f'toolu_{idx}')),
            'name': str(getattr(block, 'name', '')),
            'json_buf': initial_json,
        }
    elif btype in ('text', 'thinking'):
        state.blocks[idx] = {'type': str(btype)}
    return []


def _handle_block_delta(event: Any, state: _StreamState) -> list[ModelStreamChunk]:
    idx = int(getattr(event, 'index', 0) or 0)
    delta = getattr(event, 'delta', None)
    if delta is None:
        return []
    dtype = getattr(delta, 'type', '')
    if dtype == 'text_delta':
        text = str(getattr(delta, 'text', '') or '')
        return [ModelStreamChunk(delta_text=text)] if text else []
    if dtype == 'thinking_delta':
        thinking = str(getattr(delta, 'thinking', '') or '')
        return [ModelStreamChunk(delta_thinking=thinking)] if thinking else []
    if dtype == 'input_json_delta':
        slot = state.blocks.get(idx)
        if slot is not None and slot.get('type') == 'tool_use':
            slot['json_buf'] += str(getattr(delta, 'partial_json', '') or '')
    return []


def _handle_block_stop(event: Any, state: _StreamState) -> list[ModelStreamChunk]:
    idx = int(getattr(event, 'index', 0) or 0)
    slot = state.blocks.pop(idx, None)
    if slot is None or slot.get('type') != 'tool_use':
        return []
    args = _parse_tool_input(slot.get('json_buf', ''))
    return [
        ModelStreamChunk(
            tool_call=ToolCallBlock(
                call_id=slot['id'],
                name=slot['name'],
                arguments=args,
            )
        )
    ]


def _handle_message_delta(event: Any, state: _StreamState) -> list[ModelStreamChunk]:
    delta = getattr(event, 'delta', None)
    usage = getattr(event, 'usage', None)
    if usage is not None:
        state.output_tokens = int(getattr(usage, 'output_tokens', state.output_tokens) or 0)
    stop_reason = getattr(delta, 'stop_reason', None) if delta is not None else None
    total = state.input_tokens + state.output_tokens
    model_usage = ModelUsage(
        input_tokens=state.input_tokens,
        output_tokens=state.output_tokens,
        total_tokens=total,
    )
    return [ModelStreamChunk(finish_reason=str(stop_reason) if stop_reason else None, usage=model_usage)]


class AnthropicModelPlugin:
    """Plugin mounting AnthropicModelService onto Context under MODEL_SERVICE."""

    name: str = 'model-anthropic'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount AnthropicModelService and register MODEL_SERVICE."""
        resolved = _resolve_config(config)
        service = AnthropicModelService(resolved)
        ctx.scope.effect(service.close)
        ctx.provide(MODEL_SERVICE, service)


assert isinstance(AnthropicModelService(), ModelService)
