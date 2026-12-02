"""Bounded exponential backoff retry plugin hooked onto agent/request-error."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from harness.kernel.service import ServiceKey
from harness.plugins.models import is_transient_model_error

if TYPE_CHECKING:
    from harness.kernel.context import Context

SleepFn = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ModelRetryConfig:
    """Configuration for bounded transient request-error retries."""

    max_retries: int = 3
    base_delay_s: float = 0.25
    max_delay_s: float = 8.0
    backoff_factor: float = 2.0
    priority: int = 50


@dataclass(frozen=True, slots=True)
class RequestErrorDecision:
    """Structured decision returned by agent/request-error bail handlers."""

    action: Literal['retry', 'abort']
    delay_s: float = 0.0
    compacted: bool = False
    reason: str = ''


def _resolve_config(config: Any) -> ModelRetryConfig:
    if config is None:
        return ModelRetryConfig()
    if isinstance(config, ModelRetryConfig):
        return config
    if isinstance(config, Mapping):
        return ModelRetryConfig(
            max_retries=int(config.get('max_retries', 3)),
            base_delay_s=float(config.get('base_delay_s', 0.25)),
            max_delay_s=float(config.get('max_delay_s', 8.0)),
            backoff_factor=float(config.get('backoff_factor', 2.0)),
            priority=int(config.get('priority', 50)),
        )
    raise TypeError(f'Unsupported ModelRetryPlugin config: {type(config).__name__}')


class ModelRetryPlugin:
    """Subscribes to agent/request-error (bail) for bounded transient backoff at step boundaries."""

    name: str = 'model-retry'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    def __init__(self, *, sleep_fn: SleepFn = asyncio.sleep) -> None:
        self._sleep_fn = sleep_fn

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register the agent/request-error bail listener on ctx.events."""
        resolved = _resolve_config(config)
        if resolved.max_retries < 0:
            raise ValueError('max_retries must be >= 0')
        if resolved.base_delay_s < 0 or resolved.max_delay_s < 0:
            raise ValueError('delays must be >= 0')

        async def _on_request_error(error_ctx: Mapping[str, Any]) -> RequestErrorDecision | None:
            exc = error_ctx.get('error')
            if not isinstance(exc, BaseException) or not is_transient_model_error(exc):
                return None
            attempt = int(error_ctx.get('attempt', 0))
            if attempt >= resolved.max_retries:
                return None
            cancel_check = error_ctx.get('is_cancelled')
            if callable(cancel_check) and cancel_check():
                return None
            raw_delay = resolved.base_delay_s * (resolved.backoff_factor**attempt)
            delay_s = min(resolved.max_delay_s, raw_delay)
            if delay_s > 0:
                await self._sleep_fn(delay_s)
            return RequestErrorDecision(
                action='retry',
                delay_s=delay_s,
                compacted=False,
                reason=f'transient_error:{type(exc).__name__}',
            )

        ctx.events.on('agent/request-error', _on_request_error, priority=resolved.priority)
