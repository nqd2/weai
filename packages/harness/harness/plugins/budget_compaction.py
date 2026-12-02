"""Dual-boundary budget enforcement and lossless SurfaceOp turn compaction plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.plugins.models import (
    RequestErrorDecision,
    blocks_to_text,
    count_content_tokens,
    deterministic_dumps,
    is_context_overflow_error,
)
from harness.seams.model import MODEL_SERVICE, ModelRequest, ModelService, SerializedRequest
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import ChatMessage, SurfaceOp

if TYPE_CHECKING:
    from harness.kernel.context import Context

HARD_MAX_PREP_CHARS = 95_000
HARD_MAX_WIRE_CHARS = 100_000
HARD_MAX_WIRE_BYTES = 380_000


class RequestBudgetExceeded(RuntimeError):
    """Raised before provider dispatch when char, byte, or token budgets are exceeded."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        char_count: int = 0,
        byte_count: int = 0,
        estimated_tokens: int = 0,
        limit_chars: int = 0,
        limit_bytes: int = 0,
        limit_tokens: int = 0,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.char_count = char_count
        self.byte_count = byte_count
        self.estimated_tokens = estimated_tokens
        self.limit_chars = limit_chars
        self.limit_bytes = limit_bytes
        self.limit_tokens = limit_tokens


@dataclass(frozen=True, slots=True)
class BudgetCompactionConfig:
    """Configuration for BudgetCompactionPlugin (limits cannot exceed hard ceilings)."""

    max_prep_chars: int = HARD_MAX_PREP_CHARS
    max_wire_chars: int = HARD_MAX_WIRE_CHARS
    max_wire_bytes: int = HARD_MAX_WIRE_BYTES
    max_model_tokens: int = 128_000
    reserved_output_tokens: int = 4_096
    proactive_ratio: float = 0.75
    max_overflow_retries: int = 2
    pre_step_priority: int = 100
    pre_send_priority: int = 100
    error_priority: int = 10

    def __post_init__(self) -> None:
        object.__setattr__(self, 'max_prep_chars', min(int(self.max_prep_chars), HARD_MAX_PREP_CHARS))
        object.__setattr__(self, 'max_wire_chars', min(int(self.max_wire_chars), HARD_MAX_WIRE_CHARS))
        object.__setattr__(self, 'max_wire_bytes', min(int(self.max_wire_bytes), HARD_MAX_WIRE_BYTES))
        if self.max_prep_chars < 1 or self.max_wire_chars < 1 or self.max_wire_bytes < 1:
            raise ValueError('Budget char/byte limits must be >= 1')
        if self.max_model_tokens < 2:
            raise ValueError('max_model_tokens must be >= 2')
        if not 0.0 < self.proactive_ratio <= 1.0:
            raise ValueError('proactive_ratio must be in (0.0, 1.0]')

    @property
    def available_input_tokens(self) -> int:
        """Maximum input tokens after reserving output capacity."""
        return max(1, self.max_model_tokens - max(1, self.reserved_output_tokens))


def _resolve_config(config: Any) -> BudgetCompactionConfig:
    if config is None:
        return BudgetCompactionConfig()
    if isinstance(config, BudgetCompactionConfig):
        return config
    if isinstance(config, Mapping):
        return BudgetCompactionConfig(
            max_prep_chars=int(config.get('max_prep_chars', HARD_MAX_PREP_CHARS)),
            max_wire_chars=int(config.get('max_wire_chars', HARD_MAX_WIRE_CHARS)),
            max_wire_bytes=int(config.get('max_wire_bytes', HARD_MAX_WIRE_BYTES)),
            max_model_tokens=int(config.get('max_model_tokens', 128_000)),
            reserved_output_tokens=int(config.get('reserved_output_tokens', 4_096)),
            proactive_ratio=float(config.get('proactive_ratio', 0.75)),
            max_overflow_retries=int(config.get('max_overflow_retries', 2)),
            pre_step_priority=int(config.get('pre_step_priority', 100)),
            pre_send_priority=int(config.get('pre_send_priority', 100)),
            error_priority=int(config.get('error_priority', 10)),
        )
    raise TypeError(f'Unsupported BudgetCompactionPlugin config: {type(config).__name__}')


def _is_required_instruction(msg: ChatMessage) -> bool:
    return msg.role in ('system', 'developer') or bool(msg.metadata.get('required', False))


def _is_summary_message(msg: ChatMessage) -> bool:
    return bool(msg.metadata.get('compaction_summary', False))


def _split_turns(
    messages: Sequence[ChatMessage],
) -> tuple[list[ChatMessage], list[list[ChatMessage]], list[ChatMessage]]:
    """Split messages into (required_prefix, older_complete_turns, active_turn_and_tail)."""
    required_prefix: list[ChatMessage] = []
    body: list[ChatMessage] = []
    for msg in messages:
        if _is_required_instruction(msg) and not body:
            required_prefix.append(msg)
        else:
            body.append(msg)

    if not body:
        return required_prefix, [], []

    last_user_idx = -1
    for idx, msg in enumerate(body):
        if msg.role == 'user' and not _is_summary_message(msg):
            last_user_idx = idx

    if last_user_idx == -1:
        return required_prefix, [], body

    older_flat = body[:last_user_idx]
    active_tail = body[last_user_idx:]

    older_turns: list[list[ChatMessage]] = []
    current: list[ChatMessage] = []
    for msg in older_flat:
        if msg.role == 'user' and not _is_summary_message(msg) and current:
            older_turns.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        older_turns.append(current)
    return required_prefix, older_turns, active_tail


def _summarize_turn(turn: Sequence[ChatMessage], max_chars: int = 800) -> str:
    parts: list[str] = []
    for msg in turn:
        text = blocks_to_text(msg.content).strip()
        if not text:
            continue
        snippet = text if len(text) <= 240 else f'{text[:220]}...'
        parts.append(f'{msg.role}: {snippet}')
    joined = ' | '.join(parts) if parts else 'empty turn'
    if len(joined) > max_chars:
        return f'{joined[: max_chars - 3]}...'
    return joined


def _merge_summary_message(
    existing_summary: ChatMessage | None,
    newly_compacted: Sequence[list[ChatMessage]],
) -> ChatMessage:
    lines: list[str] = []
    if existing_summary is not None:
        prev = blocks_to_text(existing_summary.content).strip()
        if prev:
            lines.append(prev)
    else:
        lines.append('[Earlier conversation summary]')
    for turn in newly_compacted:
        lines.append(f'- {_summarize_turn(turn)}')
    combined = '\n'.join(lines)
    if len(combined) > 3200:
        combined = f'[Earlier conversation summary]\n...{combined[-3100:]}'
    return ChatMessage(role='user', content=combined, metadata={'compaction_summary': True})


def _measure_preparation(
    messages: Sequence[ChatMessage],
    tools: Sequence[Mapping[str, Any]],
    *,
    model: str,
    model_service: ModelService | None,
) -> SerializedRequest:
    if model_service is not None:
        req = ModelRequest(model=model, messages=tuple(messages), tools=tuple(tools))
        return model_service.serialize_request(req)
    raw = deterministic_dumps(
        {
            'model': model,
            'messages': [
                {'role': m.role, 'content': blocks_to_text(m.content), 'name': m.name}
                for m in messages
            ],
            'tools': [dict(t) for t in tools],
        }
    )
    return SerializedRequest(
        body_json=raw,
        char_count=len(raw),
        byte_count=len(raw.encode('utf-8')),
        estimated_tokens=count_content_tokens(messages, model=model),
    )


def _needs_compaction(
    metrics: SerializedRequest,
    *,
    char_limit: int,
    byte_limit: int,
    token_limit: int,
    ratio: float,
) -> bool:
    return (
        metrics.char_count >= int(char_limit * ratio)
        or metrics.byte_count >= int(byte_limit * ratio)
        or metrics.estimated_tokens >= int(token_limit * ratio)
    )


def _exceeds_hard_limits(
    metrics: SerializedRequest,
    *,
    char_limit: int,
    byte_limit: int,
    token_limit: int,
) -> RequestBudgetExceeded | None:
    if metrics.char_count > char_limit:
        return RequestBudgetExceeded(
            'request_char_limit_exceeded',
            f'Serialized request {metrics.char_count} chars exceeds limit {char_limit}',
            char_count=metrics.char_count,
            byte_count=metrics.byte_count,
            estimated_tokens=metrics.estimated_tokens,
            limit_chars=char_limit,
            limit_bytes=byte_limit,
            limit_tokens=token_limit,
        )
    if metrics.byte_count > byte_limit:
        return RequestBudgetExceeded(
            'request_byte_limit_exceeded',
            f'Serialized request {metrics.byte_count} UTF-8 bytes exceeds limit {byte_limit}',
            char_count=metrics.char_count,
            byte_count=metrics.byte_count,
            estimated_tokens=metrics.estimated_tokens,
            limit_chars=char_limit,
            limit_bytes=byte_limit,
            limit_tokens=token_limit,
        )
    if metrics.estimated_tokens > token_limit:
        return RequestBudgetExceeded(
            'model_context_budget_exceeded',
            f'Estimated {metrics.estimated_tokens} tokens exceeds input budget {token_limit}',
            char_count=metrics.char_count,
            byte_count=metrics.byte_count,
            estimated_tokens=metrics.estimated_tokens,
            limit_chars=char_limit,
            limit_bytes=byte_limit,
            limit_tokens=token_limit,
        )
    return None


def _extract_compaction_seq_range(
    compacted_turns: Sequence[list[ChatMessage]],
    metadata: Mapping[str, Any],
) -> tuple[int, int] | None:
    seqs: list[int] = []
    for turn in compacted_turns:
        for msg in turn:
            for key in ('event_seq', 'seq', 'start_seq', 'end_seq'):
                val = msg.metadata.get(key)
                if isinstance(val, int) and val > 0:
                    seqs.append(val)
    if seqs:
        return min(seqs), max(seqs)
    turn_ranges = metadata.get('turn_seq_ranges')
    if isinstance(turn_ranges, Sequence) and turn_ranges:
        collected: list[tuple[int, int]] = []
        for item in turn_ranges[: len(compacted_turns)]:
            if isinstance(item, (tuple, list)) and len(item) == 2:
                collected.append((int(item[0]), int(item[1])))
        if collected:
            return min(s for s, _ in collected), max(e for _, e in collected)
    return None


async def _persist_surface_compaction(
    storage: StorageService | None,
    *,
    run_id: str,
    session_id: str,
    summary_text: str,
    seq_range: tuple[int, int] | None,
) -> SurfaceOp | None:
    if storage is None or not run_id or not session_id or seq_range is None:
        return None
    start_seq, end_seq = seq_range
    if start_seq < 1 or end_seq < start_seq:
        return None
    op = SurfaceOp(op='replace', start_seq=start_seq, end_seq=end_seq, summary=summary_text)
    await storage.append_event(
        run_id,
        session_id=session_id,
        kind='compaction/summary',
        payload={'start_seq': start_seq, 'end_seq': end_seq, 'summary': summary_text},
        surface_op=op,
    )
    await storage.project_surface(run_id)
    return op


def compact_complete_older_turns(
    messages: Sequence[ChatMessage],
    *,
    tools: Sequence[Mapping[str, Any]],
    model: str,
    model_service: ModelService | None,
    char_limit: int,
    byte_limit: int,
    token_limit: int,
    proactive_ratio: float,
    force_one: bool = False,
) -> tuple[list[ChatMessage], list[list[ChatMessage]], ChatMessage | None]:
    """Drop complete older turns until within proactive budget while keeping active turn intact."""
    prefix, older_turns, active_tail = _split_turns(messages)
    existing_summary: ChatMessage | None = None
    compactable: list[list[ChatMessage]] = []
    for turn in older_turns:
        if len(turn) == 1 and _is_summary_message(turn[0]) and existing_summary is None:
            existing_summary = turn[0]
        else:
            compactable.append(turn)

    dropped: list[list[ChatMessage]] = []
    remaining_turns = list(compactable)

    def _assemble_candidate() -> list[ChatMessage]:
        out = list(prefix)
        if dropped:
            out.append(_merge_summary_message(existing_summary, dropped))
        elif existing_summary is not None:
            out.append(existing_summary)
        for turn in remaining_turns:
            out.extend(turn)
        out.extend(active_tail)
        return out

    if force_one and remaining_turns:
        dropped.append(remaining_turns.pop(0))

    candidate = _assemble_candidate()
    metrics = _measure_preparation(candidate, tools, model=model, model_service=model_service)
    while remaining_turns and _needs_compaction(
        metrics,
        char_limit=char_limit,
        byte_limit=byte_limit,
        token_limit=token_limit,
        ratio=proactive_ratio,
    ):
        dropped.append(remaining_turns.pop(0))
        candidate = _assemble_candidate()
        metrics = _measure_preparation(candidate, tools, model=model, model_service=model_service)

    summary_msg = _merge_summary_message(existing_summary, dropped) if dropped else None
    return candidate, dropped, summary_msg


class BudgetCompactionPlugin:
    """Enforces 95k prep / 100k wire JSON / 380kB / token budgets and SurfaceOp compaction."""

    name: str = 'budget-compaction'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = (MODEL_SERVICE, STORAGE_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register agent/pre-step, model/pre-send, and agent/request-error hooks."""
        resolved = _resolve_config(config)

        async def _on_pre_step(
            payload: dict[str, Any],
            next_fn: Callable[[dict[str, Any]], Awaitable[Any]],
        ) -> Any:
            return await self._handle_pre_step(ctx, resolved, payload, next_fn)

        async def _on_pre_send(
            payload: dict[str, Any],
            next_fn: Callable[[dict[str, Any]], Awaitable[Any]],
        ) -> Any:
            return await self._handle_pre_send(ctx, resolved, payload, next_fn)

        async def _on_request_error(error_ctx: Mapping[str, Any]) -> RequestErrorDecision | None:
            return await self._handle_request_error(ctx, resolved, error_ctx)

        ctx.events.on('agent/pre-step', _on_pre_step, priority=resolved.pre_step_priority)
        ctx.events.on('model/pre-send', _on_pre_send, priority=resolved.pre_send_priority)
        ctx.events.on('agent/request-error', _on_request_error, priority=resolved.error_priority)

    async def _handle_pre_step(
        self,
        ctx: Context,
        cfg: BudgetCompactionConfig,
        payload: dict[str, Any],
        next_fn: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> Any:
        model_service = ctx.try_get(MODEL_SERVICE)
        storage = ctx.try_get(STORAGE_SERVICE)
        messages: list[ChatMessage] = list(payload.get('messages', ()))
        tools: list[Mapping[str, Any]] = list(payload.get('tools', ()))
        model = str(payload.get('model') or 'gpt-4o-mini')
        prep_limit = min(int(payload.get('budget_chars', cfg.max_prep_chars)), cfg.max_prep_chars)
        byte_limit = min(int(payload.get('max_wire_bytes', cfg.max_wire_bytes)), cfg.max_wire_bytes)
        token_limit = cfg.available_input_tokens

        metrics = _measure_preparation(messages, tools, model=model, model_service=model_service)
        if _needs_compaction(
            metrics,
            char_limit=prep_limit,
            byte_limit=byte_limit,
            token_limit=token_limit,
            ratio=cfg.proactive_ratio,
        ):
            messages, dropped, summary_msg = compact_complete_older_turns(
                messages,
                tools=tools,
                model=model,
                model_service=model_service,
                char_limit=prep_limit,
                byte_limit=byte_limit,
                token_limit=token_limit,
                proactive_ratio=cfg.proactive_ratio,
            )
            if dropped and summary_msg is not None:
                metadata = dict(payload.get('metadata') or {})
                seq_range = _extract_compaction_seq_range(dropped, metadata)
                await _persist_surface_compaction(
                    storage,
                    run_id=str(payload.get('run_id', '')),
                    session_id=str(payload.get('session_id', '')),
                    summary_text=blocks_to_text(summary_msg.content),
                    seq_range=seq_range,
                )
                payload['messages'] = messages
                metadata['compacted_turns'] = int(metadata.get('compacted_turns', 0)) + len(dropped)
                payload['metadata'] = metadata
            metrics = _measure_preparation(messages, tools, model=model, model_service=model_service)

        exceeded = _exceeds_hard_limits(
            metrics,
            char_limit=prep_limit,
            byte_limit=byte_limit,
            token_limit=token_limit,
        )
        if exceeded is not None:
            raise exceeded
        return await next_fn(payload)

    async def _handle_pre_send(
        self,
        ctx: Context,
        cfg: BudgetCompactionConfig,
        payload: dict[str, Any],
        next_fn: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> Any:
        model_service = ctx.try_get(MODEL_SERVICE)
        request = payload.get('request')
        serialized: SerializedRequest | None = None
        if isinstance(request, ModelRequest) and model_service is not None:
            serialized = model_service.serialize_request(request)
            payload['serialized'] = serialized
        elif isinstance(payload.get('serialized'), SerializedRequest):
            serialized = payload['serialized']
        elif isinstance(request, ModelRequest):
            serialized = _measure_preparation(
                request.messages, request.tools, model=request.model, model_service=None
            )
            payload['serialized'] = serialized

        if serialized is None:
            raise ValueError('model/pre-send requires ModelRequest or SerializedRequest')

        exceeded = _exceeds_hard_limits(
            serialized,
            char_limit=cfg.max_wire_chars,
            byte_limit=cfg.max_wire_bytes,
            token_limit=cfg.available_input_tokens,
        )
        if exceeded is not None:
            raise exceeded
        return await next_fn(payload)

    async def _handle_request_error(
        self,
        ctx: Context,
        cfg: BudgetCompactionConfig,
        error_ctx: Mapping[str, Any],
    ) -> RequestErrorDecision | None:
        exc = error_ctx.get('error')
        if not isinstance(exc, BaseException) or not is_context_overflow_error(exc):
            return None
        overflow_retries = int(error_ctx.get('overflow_retries', 0))
        if overflow_retries >= cfg.max_overflow_retries:
            return None

        raw_messages = error_ctx.get('messages')
        if not isinstance(raw_messages, Sequence):
            return None
        model_service = ctx.try_get(MODEL_SERVICE)
        storage = ctx.try_get(STORAGE_SERVICE)
        model = str(error_ctx.get('model') or 'gpt-4o-mini')
        tools = list(error_ctx.get('tools') or ())
        compacted, dropped, summary_msg = compact_complete_older_turns(
            list(raw_messages),
            tools=tools,
            model=model,
            model_service=model_service,
            char_limit=cfg.max_prep_chars,
            byte_limit=cfg.max_wire_bytes,
            token_limit=cfg.available_input_tokens,
            proactive_ratio=cfg.proactive_ratio,
            force_one=True,
        )
        if not dropped or summary_msg is None:
            return None

        metadata = dict(error_ctx.get('metadata') or {})
        seq_range = _extract_compaction_seq_range(dropped, metadata)
        await _persist_surface_compaction(
            storage,
            run_id=str(error_ctx.get('run_id', '')),
            session_id=str(error_ctx.get('session_id', '')),
            summary_text=blocks_to_text(summary_msg.content),
            seq_range=seq_range,
        )
        if isinstance(error_ctx, dict):
            error_ctx['messages'] = compacted
        return RequestErrorDecision(
            action='retry',
            delay_s=0.0,
            compacted=True,
            reason='context_overflow_compacted',
        )
