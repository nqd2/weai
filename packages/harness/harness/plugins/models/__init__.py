"""Model provider adapters, token estimation, and request-error retry plugins."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from harness.seams.types import (
    ChatMessage,
    ContentBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
)

_CONTEXT_OVERFLOW_MARKERS = (
    'context_length_exceeded',
    'context_overflow',
    'context_budget_exceeded',
    'request_char_limit_exceeded',
    'request_byte_limit_exceeded',
    'maximum context length',
    'prompt is too long',
    'too many tokens',
    'input is too long',
    'request too large',
    'payload too large',
)


class ModelProviderError(RuntimeError):
    """Normalized provider invocation error carrying retry/overflow classification."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        is_transient: bool = False,
        is_context_overflow: bool = False,
        provider: str = '',
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.is_transient = is_transient
        self.is_context_overflow = is_context_overflow
        self.provider = provider


def assert_not_ollama(
    *,
    model: str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
) -> None:
    """Reject any Ollama configuration or model target per product policy."""
    for label, raw in (('model', model), ('base_url', base_url), ('provider', provider)):
        if not raw:
            continue
        lowered = raw.strip().lower()
        if 'ollama' in lowered or ':11434' in lowered:
            raise ValueError(f'Forbidden Ollama {label} {raw!r}: Ollama is outside the harness target')


def deterministic_dumps(payload: Any) -> str:
    """Serialize wire JSON deterministically using compact UTF-8 JSON."""
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def blocks_to_text(content: str | Sequence[ContentBlock]) -> str:
    """Extract plain text representation from string or content block sequence."""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, TextBlock):
            parts.append(block.text)
        elif isinstance(block, ThinkingBlock):
            parts.append(block.thinking)
        elif isinstance(block, ToolCallBlock):
            parts.append(f'{block.name}({deterministic_dumps(dict(block.arguments))})')
        elif isinstance(block, ToolResultBlock):
            inner = blocks_to_text(block.content)
            parts.append(inner)
    return '\n'.join(part for part in parts if part)


def _fallback_token_estimate(text: str) -> int:
    """CJK-safe token estimator when tiktoken is unavailable or fails."""
    if not text:
        return 0
    non_ascii = sum(not ch.isascii() for ch in text)
    ascii_text = ''.join(ch for ch in text if ch.isascii())
    lexical = sum(max(1, math.ceil(len(word) / 4)) for word in re.findall(r'\w+', ascii_text))
    punctuation = sum(not (ch.isalnum() or ch.isspace()) for ch in ascii_text)
    return max(1, non_ascii + lexical + punctuation)


def estimate_tokens(text: str, *, model: str | None = None) -> int:
    """Count tokens using tiktoken with a deterministic CJK-safe fallback."""
    if not text:
        return 0
    try:
        import tiktoken

        encoding = None
        if model:
            try:
                encoding = tiktoken.encoding_for_model(model)
            except KeyError:
                encoding = None
        if encoding is None:
            encoding = tiktoken.get_encoding('cl100k_base')
        return len(encoding.encode(text))
    except Exception:
        return _fallback_token_estimate(text)


def count_content_tokens(
    content: str | Sequence[ChatMessage],
    *,
    model: str | None = None,
) -> int:
    """Estimate tokens for either raw text or normalized ChatMessage sequences."""
    if isinstance(content, str):
        return estimate_tokens(content, model=model)
    total = 0
    for message in content:
        total += 4
        if message.name:
            total += estimate_tokens(message.name, model=model)
        total += estimate_tokens(blocks_to_text(message.content), model=model)
    return total


def normalize_tool_schema(tool: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a tool definition mapping into canonical name/description/parameters fields."""
    if 'function' in tool and isinstance(tool['function'], Mapping):
        fn = tool['function']
        return {
            'name': str(fn.get('name', '')),
            'description': str(fn.get('description', '')),
            'parameters': dict(fn.get('parameters') or {'type': 'object', 'properties': {}}),
        }
    return {
        'name': str(tool.get('name', '')),
        'description': str(tool.get('description', '')),
        'parameters': dict(
            tool.get('parameters')
            or tool.get('parameters_schema')
            or tool.get('input_schema')
            or {'type': 'object', 'properties': {}}
        ),
    }


def is_context_overflow_error(exc: BaseException) -> bool:
    """Return True if ``exc`` represents a model context-window or payload-size overflow."""
    if isinstance(exc, ModelProviderError) and exc.is_context_overflow:
        return True
    status_code = getattr(exc, 'status_code', None)
    if status_code == 413:
        return True
    code = str(getattr(exc, 'code', '') or '').lower()
    text = f'{code} {exc}'.lower()
    return any(marker in text for marker in _CONTEXT_OVERFLOW_MARKERS)


def is_transient_model_error(exc: BaseException) -> bool:
    """Return True if ``exc`` is a transient rate-limit, 5xx, timeout, or transport error."""
    if is_context_overflow_error(exc):
        return False
    if isinstance(exc, ModelProviderError):
        return exc.is_transient
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status_code = getattr(exc, 'status_code', None)
    if isinstance(status_code, int) and (status_code == 429 or 500 <= status_code < 600):
        return True
    name = type(exc).__name__.lower()
    return any(
        token in name
        for token in (
            'ratelimit',
            'timeout',
            'apiconnection',
            'internalserver',
            'serviceunavailable',
            'transporterror',
            'connecterror',
            'readerror',
        )
    )


from harness.plugins.models.anthropic_adapter import (  # noqa: E402
    AnthropicModelConfig,
    AnthropicModelPlugin,
    AnthropicModelService,
)
from harness.plugins.models.openai_adapter import (  # noqa: E402
    OpenAIModelConfig,
    OpenAIModelPlugin,
    OpenAIModelService,
)
from harness.plugins.models.retry_plugin import (  # noqa: E402
    ModelRetryConfig,
    ModelRetryPlugin,
    RequestErrorDecision,
)

__all__ = [
    'AnthropicModelConfig',
    'AnthropicModelPlugin',
    'AnthropicModelService',
    'ModelProviderError',
    'ModelRetryConfig',
    'ModelRetryPlugin',
    'OpenAIModelConfig',
    'OpenAIModelPlugin',
    'OpenAIModelService',
    'RequestErrorDecision',
    'assert_not_ollama',
    'blocks_to_text',
    'count_content_tokens',
    'deterministic_dumps',
    'estimate_tokens',
    'is_context_overflow_error',
    'is_transient_model_error',
    'normalize_tool_schema',
]
