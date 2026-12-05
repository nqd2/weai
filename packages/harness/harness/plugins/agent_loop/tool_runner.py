"""Tool batch grouping, concurrent/sequential execution, and pause/quarantine handling."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.codec import build_remaining_budget_chars, save_checkpoint
from harness.plugins.agent_loop.config import RunExecutionState, resolve_execution_policy
from harness.seams.storage import StorageService
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext, ToolService
from harness.seams.types import ChatMessage, LeaseRecord, ToolCallBlock, ToolResultBlock, TurnEvent

if TYPE_CHECKING:
    from harness.kernel.context import Context

PersistAndPublishFn = Callable[..., Awaitable[TurnEvent]]
CheckCancelledFn = Callable[[str, asyncio.Event], Awaitable[bool]]
FinalizeCancelledFn = Callable[[Any, RunExecutionState, LeaseRecord, str], Awaitable[None]]


def is_pause_exception(exc: BaseException) -> str | None:
    """Classify exceptions that pause a run for approval or user input."""
    state = getattr(exc, 'pause_state', None)
    if state in ('waiting_approval', 'waiting_user_input'):
        return str(state)
    name = type(exc).__name__
    if name == 'ToolApprovalRequiredError':
        return 'waiting_approval'
    if name == 'UserInputRequiredError':
        return 'waiting_user_input'
    return None


def is_quarantine_exception(exc: BaseException) -> bool:
    """Return True when a tool failure leaves an external side effect in unknown state."""
    if getattr(exc, 'is_quarantined', False):
        return True
    name = type(exc).__name__
    return name in ('ToolOutcomeUnknownError', 'QuarantinedInvocationError')


def group_tool_batches(
    calls: Sequence[ToolCallBlock],
    tool_service: ToolService | None,
) -> list[tuple[bool, list[ToolCallBlock]]]:
    """Group consecutive read-only calls into concurrent batches and mutating calls sequentially."""
    batches: list[tuple[bool, list[ToolCallBlock]]] = []
    for call in calls:
        defn = tool_service.get(call.name) if tool_service is not None else None
        is_concurrent = bool(defn is not None and defn.read_only)
        if is_concurrent and batches and batches[-1][0]:
            batches[-1][1].append(call)
        else:
            batches.append((is_concurrent, [call]))
    return batches


class ToolStepRunner:
    """Executes tool call batches for a step and handles pause/quarantine transitions."""

    def __init__(
        self,
        ctx: Context,
        *,
        persist_and_publish: PersistAndPublishFn,
        check_cancelled: CheckCancelledFn,
        finalize_cancelled: FinalizeCancelledFn,
    ) -> None:
        self._ctx = ctx
        self._persist_and_publish = persist_and_publish
        self._check_cancelled = check_cancelled
        self._finalize_cancelled = finalize_cancelled

    async def process_step_tools(
        self,
        storage: StorageService,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        cancel_evt: asyncio.Event,
        tool_calls: Sequence[ToolCallBlock],
    ) -> bool:
        """Execute tool calls (concurrent read-only, sequential mutating); return True if paused."""
        tool_service = self._ctx.get(TOOL_SERVICE)
        all_results = list(state.completed_step_results)
        remaining = list(tool_calls)

        for is_concurrent, batch in group_tool_batches(remaining, tool_service):
            if await self._check_cancelled(state.run_id, cancel_evt):
                await self._finalize_cancelled(run_ctx, state, lease, 'cancelled_before_tools')
                return True

            if is_concurrent and len(batch) > 1:
                results, paused = await self._run_concurrent_batch(
                    storage, run_ctx, state, lease, batch, remaining, all_results
                )
            else:
                results, paused = await self._run_sequential_batch(
                    storage, run_ctx, state, lease, batch, remaining, all_results
                )
            if paused:
                return True
            all_results.extend(results)
            for done_call in batch:
                if done_call in remaining:
                    remaining.remove(done_call)

        state.pending_tool_calls = []
        state.completed_step_results = []
        if all_results:
            state.messages.append(ChatMessage(role='tool', content=tuple(all_results)))
        return False

    async def _invoke_tool_call_only(
        self,
        run_ctx: Context,
        state: RunExecutionState,
        call: ToolCallBlock,
    ) -> ToolResultBlock:
        tool_service = self._ctx.get(TOOL_SERVICE)
        principal = run_ctx.principal
        assert principal is not None
        meta = {
            'supports_approval_pause': True,
            'pause_on_ask': True,
            'approvals': dict(state.approvals),
            'approval_resolutions': dict(state.approvals),
            'remaining_budget_chars': build_remaining_budget_chars(state.messages),
        }
        exec_ctx = ToolExecutionContext(
            run_id=state.run_id,
            session_id=state.session_id,
            call_id=call.call_id,
            principal=principal,
            policy=resolve_execution_policy(state.metadata),
            metadata=meta,
        )
        return await tool_service.invoke(call.name, call.arguments, exec_ctx)

    async def _emit_tool_started(self, run_ctx: Context, state: RunExecutionState, call: ToolCallBlock) -> None:
        await self._persist_and_publish(
            run_ctx,
            run_id=state.run_id,
            session_id=state.session_id,
            kind='tool/call_started',
            payload={'step': state.step, 'call_id': call.call_id, 'tool_name': call.name},
        )

    async def _emit_tool_finished(
        self, run_ctx: Context, state: RunExecutionState, call: ToolCallBlock, result: ToolResultBlock
    ) -> None:
        await self._persist_and_publish(
            run_ctx,
            run_id=state.run_id,
            session_id=state.session_id,
            kind='tool/call_finished',
            payload={
                'step': state.step,
                'call_id': call.call_id,
                'tool_name': call.name,
                'is_error': result.is_error,
                'artifact_id': result.artifact_ref.artifact_id if result.artifact_ref else None,
            },
        )

    async def _run_concurrent_batch(
        self,
        storage: StorageService,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        batch: Sequence[ToolCallBlock],
        remaining: Sequence[ToolCallBlock],
        completed_so_far: list[ToolResultBlock],
    ) -> tuple[list[ToolResultBlock], bool]:
        for call in batch:
            await self._emit_tool_started(run_ctx, state, call)
        tasks = [self._invoke_tool_call_only(run_ctx, state, call) for call in batch]
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        results: list[ToolResultBlock] = []
        for call, outcome in zip(batch, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                paused = await self._handle_tool_exception(
                    storage, run_ctx, state, lease, call, remaining, completed_so_far + results, outcome
                )
                if paused:
                    return results, True
                raise outcome
            await self._emit_tool_finished(run_ctx, state, call, outcome)
            results.append(outcome)
        return results, False

    async def _run_sequential_batch(
        self,
        storage: StorageService,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        batch: Sequence[ToolCallBlock],
        remaining: Sequence[ToolCallBlock],
        completed_so_far: list[ToolResultBlock],
    ) -> tuple[list[ToolResultBlock], bool]:
        results: list[ToolResultBlock] = []
        for call in batch:
            try:
                await self._emit_tool_started(run_ctx, state, call)
                res = await self._invoke_tool_call_only(run_ctx, state, call)
                await self._emit_tool_finished(run_ctx, state, call, res)
                results.append(res)
            except BaseException as exc:
                paused = await self._handle_tool_exception(
                    storage, run_ctx, state, lease, call, remaining, completed_so_far + results, exc
                )
                if paused:
                    return results, True
                raise
        return results, False

    async def _handle_tool_exception(
        self,
        storage: StorageService,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        call: ToolCallBlock,
        remaining: Sequence[ToolCallBlock],
        completed_results: Sequence[ToolResultBlock],
        exc: BaseException,
    ) -> bool:
        pause_state = is_pause_exception(exc)
        if pause_state is not None:
            state.pending_tool_calls = list(remaining)
            state.completed_step_results = list(completed_results)
            await save_checkpoint(
                storage,
                state,
                paused_call_id=call.call_id,
                paused_reason=pause_state,
            )
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/paused',
                payload={'status': pause_state, 'call_id': call.call_id, 'tool_name': call.name},
            )
            await storage.update_run_status(
                state.run_id,
                status=pause_state,  # type: ignore[arg-type]
                fencing_token=lease.fencing_token,
            )
            return True

        if is_quarantine_exception(exc):
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/quarantined',
                payload={'call_id': call.call_id, 'tool_name': call.name, 'error': str(exc)},
            )
            await storage.update_run_status(
                state.run_id,
                status='quarantined',
                error=str(exc),
                fencing_token=lease.fencing_token,
            )
            return True
        return False
