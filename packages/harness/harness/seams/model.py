"""Model capability seam for streaming completions, request serialization, and token counting."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.types import ChatMessage, ToolCallBlock


@dataclass(frozen=True, slots=True)
class ModelUsage:
    """Token accounting reported by a model provider."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """Provider-agnostic model completion request."""

    model: str
    messages: tuple[ChatMessage, ...]
    tools: tuple[Mapping[str, Any], ...] = ()
    temperature: float | None = None
    max_tokens: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SerializedRequest:
    """Exact wire-serialized JSON payload and measured budgets before dispatch."""

    body_json: str
    char_count: int
    byte_count: int
    estimated_tokens: int


@dataclass(frozen=True, slots=True)
class ModelStreamChunk:
    """Normalized incremental chunk emitted from a model stream."""

    delta_text: str = ''
    delta_thinking: str = ''
    tool_call: ToolCallBlock | None = None
    finish_reason: str | None = None
    usage: ModelUsage | None = None


@runtime_checkable
class ModelService(Protocol):
    """Provider-agnostic LLM invocation, serialization, and token-counting contract."""

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        """Stream normalized content and tool-call chunks for ``request``."""
        ...

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        """Serialize ``request`` into exact wire JSON and measure char/byte/token budgets."""
        ...

    def count_tokens(
        self,
        content: str | Sequence[ChatMessage],
        *,
        model: str | None = None,
    ) -> int:
        """Estimate model tokens independently from character and byte counts."""
        ...


MODEL_SERVICE: ServiceKey[ModelService] = ServiceKey('model')
