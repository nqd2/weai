"""Model step execution: pre-step/pre-send waterfalls, streaming deltas, and error retry bail."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.codec import tool_def_to_schema
from harness.plugins.agent_loop.config import (
    _HARD_MAX_PREP_CHARS,
    _HARD_MAX_WIRE_BYTES,
    _HARD_MAX_WIRE_CHARS,
    RunExecutionState,
    resolve_execution_policy,
)
from harness.seams.model import MODEL_SERVICE, ModelRequest, ModelService, ModelUsage
from harness.seams.prompt import PROMPT_SERVICE, PromptService
from harness.seams.tools import TOOL_SERVICE
from harness.seams.types import ChatMessage, ToolCallBlock, TurnEvent

if TYPE_CHECKING:
    from harness.kernel.context import Context

PersistAndPublishFn = Callable[..., Awaitable[TurnEvent]]
CheckCancelledFn = Callable[[str, asyncio.Event], Awaitable[bool]]


async def next_chunk_or_cancel(stream_iter: AsyncIterator[Any], cancel_evt: asyncio.Event) -> Any:
    """Await the next model stream chunk while racing against cancel_evt."""
    if cancel_evt.is_set():
        raise asyncio.CancelledError()
    next_task = asyncio.create_task(anext(stream_iter))  # type: ignore[arg-type]
    cancel_task = asyncio.create_task(cancel_evt.wait())
    try:
        done, _ = await asyncio.wait({next_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_task in done and cancel_evt.is_set():
            next_task.cancel()
            await asyncio.gather(next_task, return_exceptions=True)
            raise asyncio.CancelledError()
        try:
            return next_task.result()
        except StopAsyncIteration:
            return None
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
        await asyncio.gather(cancel_task, return_exceptions=True)


async def run_model_step(
    ctx: Context,
    run_ctx: Context,
    state: RunExecutionState,
    cancel_evt: asyncio.Event,
    *,
    persist_and_publish: PersistAndPublishFn,
    check_cancelled: CheckCancelledFn,
) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
    """Run one model step including pre-step, pre-send, streaming, and error-retry bail."""
    model_service = ctx.get(MODEL_SERVICE)
    tool_service = ctx.try_get(TOOL_SERVICE)
    tool_defs = tool_service.list_schemas() if tool_service is not None else ()
    tool_schemas = [tool_def_to_schema(d) for d in tool_defs]
    prompt_service = ctx.try_get(PROMPT_SERVICE)

    attempt = 0
    overflow_retries = 0
    while True:
        pre_step_payload: dict[str, Any] = {
            'run_id': state.run_id,
            'session_id': state.session_id,
            'owner_id': state.owner_id,
            'step': state.step,
            'model': state.model,
            'messages': list(state.messages),
            'tools': list(tool_schemas),
            'system_prompt': '',
            'prompt_variables': dict(state.metadata.get('prompt_variables') or {}),
            'policy': resolve_execution_policy(state.metadata),
            'budget_chars': _HARD_MAX_PREP_CHARS,
            'max_wire_chars': _HARD_MAX_WIRE_CHARS,
            'max_wire_bytes': _HARD_MAX_WIRE_BYTES,
            'metadata': {**state.metadata, 'turn_seq_ranges': list(state.turn_seq_ranges)},
        }

        try:
            return await _dispatch_pre_step_and_stream(
                run_ctx,
                state,
                pre_step_payload,
                model_service,
                prompt_service,
                cancel_evt,
                persist_and_publish=persist_and_publish,
                check_cancelled=check_cancelled,
            )
        except Exception as exc:
            error_ctx: dict[str, Any] = {
                'run_id': state.run_id,
                'session_id': state.session_id,
                'owner_id': state.owner_id,
                'step': state.step,
                'attempt': attempt,
                'overflow_retries': overflow_retries,
                'error': exc,
                'model': state.model,
                'messages': list(pre_step_payload['messages']),
                'tools': list(tool_schemas),
                'metadata': dict(pre_step_payload['metadata']),
                'is_cancelled': cancel_evt.is_set,
            }
            decision = await run_ctx.events.bail('agent/request-error', error_ctx)
            if decision is not None and getattr(decision, 'action', None) == 'retry':
                if getattr(decision, 'compacted', False):
                    state.messages = list(error_ctx['messages'])
                    overflow_retries += 1
                else:
                    attempt += 1
                continue
            raise


async def _dispatch_pre_step_and_stream(
    run_ctx: Context,
    state: RunExecutionState,
    pre_step_payload: dict[str, Any],
    model_service: ModelService,
    prompt_service: PromptService | None,
    cancel_evt: asyncio.Event,
    *,
    persist_and_publish: PersistAndPublishFn,
    check_cancelled: CheckCancelledFn,
) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
    async def _pre_step_terminal(
        prepared: dict[str, Any],
    ) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
        msgs = list(prepared['messages'])
        if prepared.get('system_prompt') and prompt_service is not None and not any(
            m.role == 'system' and m.metadata.get('source') == 'prompt_assembler' for m in msgs
        ):
            msgs.insert(
                0,
                ChatMessage(
                    role='system',
                    content=str(prepared['system_prompt']),
                    metadata={'source': 'prompt_assembler', 'required': True},
                ),
            )
        state.messages = msgs
        req = ModelRequest(
            model=str(prepared['model']),
            messages=tuple(msgs),
            tools=tuple(prepared.get('tools') or ()),
            temperature=state.metadata.get('temperature'),
            max_tokens=state.metadata.get('max_tokens'),
            metadata=dict(state.metadata.get('model_metadata') or {}),
        )
        serialized = model_service.serialize_request(req)
        pre_send_payload = {
            'run_id': state.run_id,
            'session_id': state.session_id,
            'model': req.model,
            'request': req,
            'serialized': serialized,
        }

        async def _send_terminal(
            verified: dict[str, Any],
        ) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
            return await _consume_model_stream(
                run_ctx,
                state,
                verified['request'],
                model_service,
                cancel_evt,
                persist_and_publish=persist_and_publish,
                check_cancelled=check_cancelled,
            )

        return await run_ctx.events.waterfall('model/pre-send', pre_send_payload, _send_terminal)

    return await run_ctx.events.waterfall('agent/pre-step', pre_step_payload, _pre_step_terminal)


async def _consume_model_stream(
    run_ctx: Context,
    state: RunExecutionState,
    request: ModelRequest,
    model_service: ModelService,
    cancel_evt: asyncio.Event,
    *,
    persist_and_publish: PersistAndPublishFn,
    check_cancelled: CheckCancelledFn,
) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_calls: list[ToolCallBlock] = []
    usage: ModelUsage | None = None

    stream_iter = aiter(model_service.stream(request))
    try:
        while True:
            chunk = await next_chunk_or_cancel(stream_iter, cancel_evt)
            if chunk is None:
                break
            if await check_cancelled(state.run_id, cancel_evt):
                raise asyncio.CancelledError()
            if chunk.delta_thinking:
                thinking_parts.append(chunk.delta_thinking)
                await persist_and_publish(
                    run_ctx,
                    run_id=state.run_id,
                    session_id=state.session_id,
                    kind='assistant/thinking_delta',
                    payload={'step': state.step, 'delta': chunk.delta_thinking},
                )
            if chunk.delta_text:
                text_parts.append(chunk.delta_text)
                await persist_and_publish(
                    run_ctx,
                    run_id=state.run_id,
                    session_id=state.session_id,
                    kind='assistant/text_delta',
                    payload={'step': state.step, 'delta': chunk.delta_text},
                )
            if chunk.tool_call is not None:
                tool_calls.append(chunk.tool_call)
            if chunk.usage is not None:
                usage = chunk.usage
    finally:
        aclose = getattr(stream_iter, 'aclose', None)
        if callable(aclose):
            await aclose()

    return ''.join(text_parts), ''.join(thinking_parts), tool_calls, usage
