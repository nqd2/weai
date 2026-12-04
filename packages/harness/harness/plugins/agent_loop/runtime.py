"""AgentLoopRuntime orchestrating durable runs, leases, hooks, cancel/resume, and replay."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.codec import (
    compute_contract_versions,
    compute_request_hash,
    restore_state_from_checkpoint,
    save_checkpoint,
)
from harness.plugins.agent_loop.config import (
    _RESUMABLE_STATES,
    AgentLoopConfig,
    AgentLoopError,
    RunExecutionState,
    RunStateConflictError,
)
from harness.plugins.agent_loop.model_step import run_model_step
from harness.plugins.agent_loop.stream_hub import StreamHub
from harness.plugins.agent_loop.tool_runner import ToolStepRunner
from harness.seams.agent_loop import AgentLoopService, ChildLoopOptions, StartRunRequest
from harness.seams.model import ModelUsage
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE
from harness.seams.types import (
    ChatMessage,
    ContentBlock,
    ConversationEngineBinding,
    EventPage,
    LeaseRecord,
    RunBinding,
    RunStatus,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    TurnEvent,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context


def create_scoped_child_loop(
    ctx: Context, options: ChildLoopOptions, *, config: AgentLoopConfig = AgentLoopConfig()
) -> AgentLoopService:
    """Create a child with inherited engine settings and a scope-bound lifecycle."""
    child_config = replace(
        config,
        max_steps=options.max_steps,
        default_model=options.model or config.default_model or options.fallback_model,
    )
    child = AgentLoopRuntime(ctx, child_config)
    ctx.scope.effect(child.dispose)
    return child


class AgentLoopRuntime(AgentLoopService):
    """Concrete AgentLoopService orchestrating durable runs, hooks, leases, and replay."""

    def __init__(self, ctx: Context, config: AgentLoopConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._instance_id = uuid.uuid4().hex[:12]
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_signals: dict[str, asyncio.Event] = {}
        self._stream_hub = StreamHub()
        self._start_lock = asyncio.Lock()
        self._tool_runner = ToolStepRunner(
            ctx,
            persist_and_publish=self._persist_and_publish,
            check_cancelled=self._check_cancelled,
            finalize_cancelled=self._finalize_cancelled,
        )

    def create_child_loop(self, ctx: Context, options: ChildLoopOptions) -> AgentLoopService:
        return create_scoped_child_loop(ctx, options, config=self._config)

    def _storage(self) -> StorageService:
        return self._ctx.get(STORAGE_SERVICE)

    def _notify_waiters(self, run_id: str) -> None:
        self._stream_hub.notify_waiters(run_id)

    async def _persist_and_publish(
        self,
        run_ctx: Context,
        *,
        run_id: str,
        session_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnEvent:
        return await self._stream_hub.persist_and_publish(
            self._storage(),
            run_ctx,
            run_id=run_id,
            session_id=session_id,
            kind=kind,
            payload=payload,
        )

    async def _resolve_effective_binding(self, request: StartRunRequest) -> RunBinding:
        if self._config.engine_type and request.binding.engine_type != self._config.engine_type:
            raise ValueError(
                f'Engine type mismatch: expected {self._config.engine_type!r}, got {request.binding.engine_type!r}'
            )
        if self._config.engine_version and request.binding.engine_version != self._config.engine_version:
            raise ValueError(
                f'Engine version mismatch: expected {self._config.engine_version!r}, '
                f'got {request.binding.engine_version!r}'
            )
        tool_service = self._ctx.try_get(TOOL_SERVICE)
        skill_service = self._ctx.try_get(SKILL_SERVICE)
        tools = tool_service.list_schemas() if tool_service is not None else ()
        skill_versions: Mapping[str, str] = {}
        skill_ids = request.metadata.get('skill_ids')
        if skill_service is not None and isinstance(skill_ids, Sequence) and not isinstance(skill_ids, str):
            skill_ctx = await skill_service.resolve_context(list(skill_ids), owner_id=request.owner_id)
            skill_versions = skill_ctx.pinned_versions
        tool_ver, skill_ver = compute_contract_versions(
            tools=tools,
            messages=request.messages,
            skill_versions=skill_versions,
        )
        req_tool_ver = request.binding.tool_contract_version
        req_skill_ver = request.binding.skill_snapshot_version
        return RunBinding(
            engine_type=request.binding.engine_type,
            engine_version=request.binding.engine_version,
            engine_run_id=request.binding.engine_run_id,
            engine_thread_id=request.binding.engine_thread_id,
            tool_contract_version=tool_ver if req_tool_ver in ('', 'auto') else req_tool_ver,
            skill_snapshot_version=skill_ver if req_skill_ver in ('', 'auto') else req_skill_ver,
        )

    async def start(self, request: StartRunRequest) -> RunStatus:
        """Start a run idempotently or return the existing run matching idempotency_key."""
        storage = self._storage()
        effective_binding = await self._resolve_effective_binding(request)
        conv_binding = ConversationEngineBinding(
            engine_type=effective_binding.engine_type,
            engine_version=effective_binding.engine_version,
        )
        request_hash = compute_request_hash(request, effective_binding)

        async with self._start_lock:
            await storage.create_or_get_session(
                request.session_id,
                owner_id=request.owner_id,
                binding=conv_binding,
            )
            run_status = await storage.create_or_get_run(
                request.run_id,
                session_id=request.session_id,
                owner_id=request.owner_id,
                binding=effective_binding,
                idempotency_key=request.idempotency_key,
                request_hash=request_hash,
            )
            if run_status.status != 'queued' or run_status.run_id in self._tasks:
                return run_status

            lease = await storage.acquire_lease(
                run_status.run_id,
                owner_token=f'{self._instance_id}:{run_status.run_id}',
                ttl_seconds=self._config.lease_ttl_seconds,
            )
            run_status = await storage.update_run_status(
                run_status.run_id,
                status='running',
                fencing_token=lease.fencing_token,
            )
            state = RunExecutionState(
                run_id=run_status.run_id,
                session_id=request.session_id,
                owner_id=request.owner_id,
                binding=effective_binding,
                model=request.model or self._config.default_model,
                messages=list(request.messages),
                step=0,
                checkpoint_version=0,
                metadata=dict(request.metadata),
                pending_tool_calls=[],
                completed_step_results=[],
                approvals={},
                turn_seq_ranges=[],
            )
            self._launch_task(state, lease)
            return run_status

    def _launch_task(self, state: RunExecutionState, lease: LeaseRecord) -> None:
        cancel_evt = asyncio.Event()
        self._cancel_signals[state.run_id] = cancel_evt
        task = asyncio.create_task(self._execute_run_wrapper(state, lease, cancel_evt))
        self._tasks[state.run_id] = task

        def _cleanup(_done: asyncio.Task[None]) -> None:
            if self._tasks.get(state.run_id) is task:
                self._tasks.pop(state.run_id, None)
            self._notify_waiters(state.run_id)

        task.add_done_callback(_cleanup)

    async def dispose(self) -> None:
        """Cancel and await any active run tasks when plugin scope disposes."""
        for evt in self._cancel_signals.values():
            evt.set()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._cancel_signals.clear()

    async def stream(
        self,
        run_id: str,
        *,
        owner_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> AsyncIterator[TurnEvent | EventPage]:
        """Stream durable run events strictly after after_sequence with gap cues."""
        async for item in self._stream_hub.stream(
            self._storage(),
            run_id,
            owner_id=owner_id,
            after_sequence=after_sequence,
            limit=limit,
        ):
            yield item

    async def get_status(self, run_id: str, *, owner_id: str) -> RunStatus | None:
        """Return owner-scoped status, binding, checkpoint version, and latest sequence."""
        return await self._storage().get_run_status(run_id, owner_id=owner_id)

    async def cancel(
        self,
        run_id: str,
        *,
        owner_id: str,
        reason: str = '',
    ) -> RunStatus:
        """Idempotently request run cancellation without masking quarantined side effects."""
        storage = self._storage()
        current = await storage.get_run_status(run_id)
        if current is None:
            raise KeyError(f'Run {run_id!r} not found')
        if current.owner_id != owner_id:
            raise PermissionError(f'Principal {owner_id!r} does not own run {run_id!r}')
        if current.status == 'quarantined':
            return await storage.update_run_status(run_id, status='quarantined', cancel_requested=True)
        if current.status in ('cancelled', 'completed', 'failed'):
            return current

        cancel_evt = self._cancel_signals.get(run_id)
        if cancel_evt is not None:
            cancel_evt.set()

        if run_id in self._tasks:
            return await storage.update_run_status(run_id, status=current.status, cancel_requested=True)

        run_ctx = self._fork_run_context(current.run_id, current.session_id, current.owner_id, current.binding)
        try:
            await run_ctx.events.serial(
                'agent/turn-aborting',
                {'run_id': run_id, 'session_id': current.session_id, 'owner_id': owner_id, 'reason': reason},
            )
            await self._persist_and_publish(
                run_ctx,
                run_id=run_id,
                session_id=current.session_id,
                kind='run/cancelled',
                payload={'reason': reason or 'cancelled'},
            )
            updated = await storage.update_run_status(run_id, status='cancelled', cancel_requested=True)
            self._notify_waiters(run_id)
            return updated
        finally:
            await run_ctx.dispose()

    async def resume(
        self,
        run_id: str,
        *,
        owner_id: str,
        resolution: Mapping[str, Any] | None = None,
    ) -> RunStatus:
        """Resume a paused run after approval/input or reconciled recovery."""
        storage = self._storage()
        current = await storage.get_run_status(run_id)
        if current is None:
            raise KeyError(f'Run {run_id!r} not found')
        if current.owner_id != owner_id:
            raise PermissionError(f'Principal {owner_id!r} does not own run {run_id!r}')
        if current.status == 'completed':
            return current
        if run_id in self._tasks and current.status == 'running':
            return current
        if current.status not in _RESUMABLE_STATES:
            raise RunStateConflictError(f'Run {run_id!r} cannot resume from status {current.status!r}')

        checkpoint = await storage.load_checkpoint(run_id, expected_binding=current.binding)
        state = restore_state_from_checkpoint(
            current, checkpoint, resolution, default_model=self._config.default_model
        )
        lease = await storage.acquire_lease(
            run_id,
            owner_token=f'{self._instance_id}:{run_id}',
            ttl_seconds=self._config.lease_ttl_seconds,
        )
        updated = await storage.update_run_status(
            run_id,
            status='running',
            cancel_requested=False,
            fencing_token=lease.fencing_token,
        )
        self._launch_task(state, lease)
        return updated

    def _fork_run_context(
        self, run_id: str, session_id: str, owner_id: str, binding: RunBinding
    ) -> Context:
        host_ctx = getattr(self._ctx, '_service_host', self._ctx)
        principal = getattr(host_ctx, 'principal', None)
        if principal is None or getattr(principal, 'user_id', None) != owner_id:
            from harness.seams.types import Principal

            principal = Principal(user_id=owner_id)
        user_ctx = host_ctx.fork_user(principal)
        sess_ctx = user_ctx.fork_session(session_id)
        return sess_ctx.fork_run(run_id, binding=binding)

    async def _heartbeat_loop(
        self, run_id: str, lease: LeaseRecord, cancel_evt: asyncio.Event
    ) -> None:
        interval = max(0.05, self._config.heartbeat_interval_s)
        storage = self._storage()
        while not cancel_evt.is_set():
            await asyncio.sleep(interval)
            if cancel_evt.is_set():
                return
            await storage.heartbeat_lease(
                run_id,
                owner_token=lease.owner_token,
                fencing_token=lease.fencing_token,
                ttl_seconds=self._config.lease_ttl_seconds,
            )

    async def _execute_run_wrapper(
        self,
        state: RunExecutionState,
        lease: LeaseRecord,
        cancel_evt: asyncio.Event,
    ) -> None:
        run_ctx = self._fork_run_context(state.run_id, state.session_id, state.owner_id, state.binding)
        hb_stop = asyncio.Event()
        hb_task = asyncio.create_task(self._heartbeat_loop(state.run_id, lease, hb_stop))
        try:
            await self._execute_run(run_ctx, state, lease, cancel_evt)
        except asyncio.CancelledError:
            await self._finalize_cancelled(run_ctx, state, lease, 'task_cancelled')
        except Exception as exc:
            await self._finalize_error(run_ctx, state, lease, exc)
        finally:
            hb_stop.set()
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)
            self._cancel_signals.pop(state.run_id, None)
            await run_ctx.dispose()

    async def _execute_run(
        self,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        cancel_evt: asyncio.Event,
    ) -> None:
        storage = self._storage()
        await run_ctx.events.serial(
            'agent/turn-starting',
            {
                'run_id': state.run_id,
                'session_id': state.session_id,
                'owner_id': state.owner_id,
                'binding': state.binding,
                'messages': state.messages,
                'step': state.step,
            },
        )
        turn_start_seq = await storage.get_run_status(state.run_id)
        start_seq = (turn_start_seq.latest_sequence if turn_start_seq else 0) + 1

        if state.pending_tool_calls:
            paused = await self._tool_runner.process_step_tools(
                storage, run_ctx, state, lease, cancel_evt, state.pending_tool_calls
            )
            if paused:
                return

        while state.step < self._config.max_steps:
            if await self._check_cancelled(state.run_id, cancel_evt):
                await self._finalize_cancelled(run_ctx, state, lease, 'cancelled_before_step')
                return

            state.step += 1
            text, thinking, tool_calls, usage = await run_model_step(
                self._ctx,
                run_ctx,
                state,
                cancel_evt,
                persist_and_publish=self._persist_and_publish,
                check_cancelled=self._check_cancelled,
            )
            assistant_blocks: list[ContentBlock] = []
            if thinking:
                assistant_blocks.append(ThinkingBlock(thinking=thinking))
            if text:
                assistant_blocks.append(TextBlock(text=text))
            assistant_blocks.extend(tool_calls)
            assistant_msg = ChatMessage(role='assistant', content=tuple(assistant_blocks))
            state.messages.append(assistant_msg)

            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='assistant/message',
                payload={'step': state.step, 'text': text, 'tool_calls': [tc.name for tc in tool_calls]},
            )

            if tool_calls:
                paused = await self._tool_runner.process_step_tools(
                    storage, run_ctx, state, lease, cancel_evt, tool_calls
                )
                if paused:
                    return
                await self._save_and_emit_post_step(run_ctx, state, usage, tool_calls)
                continue

            await self._save_and_emit_post_step(run_ctx, state, usage, ())
            follow_up = await self._check_turn_stopping(run_ctx, state)
            if follow_up:
                state.messages.extend(follow_up)
                continue

            await self._record_turn_range(state, start_seq)
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/completed',
                payload={'step': state.step, 'text': text},
            )
            await storage.update_run_status(
                state.run_id, status='completed', fencing_token=lease.fencing_token
            )
            return

        raise AgentLoopError(f'Run {state.run_id!r} exceeded max_steps={self._config.max_steps}')

    async def _record_turn_range(self, state: RunExecutionState, start_seq: int) -> None:
        status = await self._storage().get_run_status(state.run_id)
        if status is not None and status.latest_sequence >= start_seq:
            state.turn_seq_ranges.append((start_seq, status.latest_sequence))

    async def _check_cancelled(self, run_id: str, cancel_evt: asyncio.Event) -> bool:
        if cancel_evt.is_set():
            return True
        status = await self._storage().get_run_status(run_id)
        return bool(status is not None and status.cancel_requested)

    async def _save_and_emit_post_step(
        self,
        run_ctx: Context,
        state: RunExecutionState,
        usage: ModelUsage | None,
        tool_calls: Sequence[ToolCallBlock],
    ) -> None:
        checkpoint = await save_checkpoint(self._storage(), state)
        await run_ctx.events.serial(
            'agent/post-step',
            {
                'run_id': state.run_id,
                'session_id': state.session_id,
                'owner_id': state.owner_id,
                'step': state.step,
                'checkpoint': checkpoint,
                'usage': usage,
                'tool_calls': tuple(tool_calls),
            },
        )

    async def _check_turn_stopping(
        self,
        run_ctx: Context,
        state: RunExecutionState,
    ) -> list[ChatMessage]:
        stop_ctx: dict[str, Any] = {
            'run_id': state.run_id,
            'session_id': state.session_id,
            'owner_id': state.owner_id,
            'step': state.step,
            'messages': list(state.messages),
            'follow_up_messages': [],
        }
        results = await run_ctx.events.serial('agent/turn-stopping', stop_ctx)
        collected: list[ChatMessage] = list(stop_ctx['follow_up_messages'])
        for res in results:
            if isinstance(res, Mapping) and 'follow_up_messages' in res:
                collected.extend(res['follow_up_messages'])
        return collected

    async def _finalize_cancelled(
        self,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        reason: str,
    ) -> None:
        storage = self._storage()
        current = await storage.get_run_status(state.run_id)
        if current is not None and current.status == 'quarantined':
            return
        await run_ctx.events.serial(
            'agent/turn-aborting',
            {'run_id': state.run_id, 'session_id': state.session_id, 'owner_id': state.owner_id, 'reason': reason},
        )
        try:
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/cancelled',
                payload={'reason': reason},
            )
            await storage.update_run_status(
                state.run_id,
                status='cancelled',
                cancel_requested=True,
                fencing_token=lease.fencing_token,
            )
        except Exception as exc:
            if type(exc).__name__ in ('StaleFenceError', 'QuarantinedInvocationError'):
                return
            raise

    async def _finalize_error(
        self,
        run_ctx: Context,
        state: RunExecutionState,
        lease: LeaseRecord,
        exc: BaseException,
    ) -> None:
        storage = self._storage()
        current = await storage.get_run_status(state.run_id)
        if current is not None and current.status == 'quarantined':
            return
        try:
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/failed',
                payload={'error': str(exc), 'error_type': type(exc).__name__},
            )
            await storage.update_run_status(
                state.run_id,
                status='failed',
                error=str(exc),
                fencing_token=lease.fencing_token,
            )
        except Exception as finalize_exc:
            if type(finalize_exc).__name__ in ('StaleFenceError', 'QuarantinedInvocationError'):
                return
            raise
