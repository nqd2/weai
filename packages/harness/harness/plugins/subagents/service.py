from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.config import AgentLoopConfig
from harness.plugins.agent_loop.runtime import AgentLoopRuntime
from harness.plugins.models import count_content_tokens
from harness.plugins.subagents.config import SubagentBudgetError, SubagentDepthError, SubagentsConfig
from harness.plugins.subagents.tool_filter import _MUTATING_MEMORY_TOOLS, _FilteredToolService
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.model import MODEL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.subagents import SubagentHandle, SubagentResult, SubagentService, SubagentSpec
from harness.seams.tools import TOOL_SERVICE
from harness.seams.types import ChatMessage, Principal, RunBinding, RunState, TurnEvent

if TYPE_CHECKING:
    from harness.kernel.context import Context


_TERMINAL_STATES: frozenset[RunState] = frozenset({'completed', 'failed', 'cancelled', 'quarantined'})


@dataclass
class _SubagentRecord:
    subagent_run_id: str
    parent_run_id: str
    parent_session_id: str
    session_id: str
    owner_id: str
    depth: int
    spec: SubagentSpec
    status: RunState = 'queued'
    output_text: str = ''
    error: str | None = None
    child_ctx: Context | None = None
    owner_scope_ctx: Context | None = None
    child_loop: AgentLoopService | None = None
    task: asyncio.Task[SubagentResult] | None = None
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    history: list[ChatMessage] = field(default_factory=list)
    tokens_used: int = 0


def _build_initial_messages(spec: SubagentSpec) -> tuple[ChatMessage, ...]:
    msgs: list[ChatMessage] = []
    if spec.context.strip():
        msgs.append(ChatMessage(role='developer', content=spec.context.strip()))
    msgs.append(ChatMessage(role='user', content=spec.task))
    return tuple(msgs)


def _extract_output_from_events(events: Sequence[TurnEvent]) -> str:
    last_assistant = ''
    for ev in events:
        if ev.kind == 'run/completed':
            text = ev.payload.get('text')
            if isinstance(text, str) and text:
                return text
        elif ev.kind == 'assistant/message':
            text = ev.payload.get('text')
            if isinstance(text, str) and text:
                last_assistant = text
    return last_assistant


def _compute_usage_tokens(usage: Any, checkpoint: Any) -> int:
    if usage is not None:
        total = getattr(usage, 'total_tokens', 0) or 0
        if total > 0:
            return int(total)
        inp = getattr(usage, 'input_tokens', 0) or 0
        out = getattr(usage, 'output_tokens', 0) or 0
        if inp + out > 0:
            return int(inp + out)
    if checkpoint is not None and isinstance(getattr(checkpoint, 'state', None), Mapping):
        raw_msgs = checkpoint.state.get('messages') or ()
        return sum(count_content_tokens(str(m.get('content', ''))) for m in raw_msgs if isinstance(m, Mapping))
    return 0


class DefaultSubagentService:
    """SubagentService implementing SessionContext isolation, depth/concurrency/budget limits, and wakeup."""

    def __init__(self, ctx: Context, config: SubagentsConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._semaphore = asyncio.Semaphore(config.max_concurrent)
        self._records: dict[str, _SubagentRecord] = {}
        self._run_depths: dict[str, int] = {}
        self._pending_wakeups: dict[str, list[dict[str, Any]]] = {}
        self._session_wakeups: dict[str, list[dict[str, Any]]] = {}

    def _stripped_names(self, spec: SubagentSpec) -> frozenset[str]:
        extra = spec.metadata.get('stripped_tools') or ()
        return _MUTATING_MEMORY_TOOLS | frozenset(self._config.stripped_tools) | frozenset(str(x) for x in extra)

    def _get_owned_record(self, subagent_run_id: str, owner_id: str) -> _SubagentRecord:
        rec = self._records.get(subagent_run_id)
        if rec is None:
            raise KeyError(f'Subagent {subagent_run_id!r} not found')
        if rec.owner_id != owner_id:
            raise PermissionError(f'Principal {owner_id!r} does not own subagent {subagent_run_id!r}')
        return rec

    def _create_child_contexts(
        self,
        owner_id: str,
        child_session_id: str,
        stripped: frozenset[str],
    ) -> tuple[Context, Context | None]:
        owner_scope_ctx: Context | None = None
        parent_principal = getattr(self._ctx, 'principal', None)
        if parent_principal is None or getattr(parent_principal, 'user_id', None) != owner_id:
            owner_scope_ctx = self._ctx.fork_user(Principal(user_id=owner_id))
            child_ctx = owner_scope_ctx.fork_session(child_session_id)
        else:
            child_ctx = self._ctx.fork_session(child_session_id)

        parent_tools = self._ctx.try_get(TOOL_SERVICE)
        if parent_tools is not None:
            child_ctx.provide(TOOL_SERVICE, _FilteredToolService(parent_tools, stripped))
        return child_ctx, owner_scope_ctx

    def _resolve_child_loop(
        self,
        child_ctx: Context,
        spec: SubagentSpec,
        step_budget: int,
    ) -> AgentLoopService:
        parent_loop = self._ctx.try_get(AGENT_LOOP_SERVICE)
        model_service = child_ctx.try_get(MODEL_SERVICE)
        storage = child_ctx.try_get(STORAGE_SERVICE)
        if model_service is not None and storage is not None and (
            parent_loop is None or isinstance(parent_loop, AgentLoopRuntime)
        ):
            base_cfg = parent_loop._config if isinstance(parent_loop, AgentLoopRuntime) else AgentLoopConfig()
            cfg = AgentLoopConfig(
                max_steps=step_budget,
                lease_ttl_seconds=base_cfg.lease_ttl_seconds,
                heartbeat_interval_s=base_cfg.heartbeat_interval_s,
                default_model=spec.model or base_cfg.default_model or self._config.default_model,
                default_tool_output_budget_chars=base_cfg.default_tool_output_budget_chars,
                engine_type=base_cfg.engine_type,
                engine_version=base_cfg.engine_version,
            )
            return AgentLoopRuntime(child_ctx, cfg)
        if parent_loop is not None:
            return parent_loop
        raise RuntimeError('Neither MODEL_SERVICE+STORAGE_SERVICE nor AGENT_LOOP_SERVICE is mounted')

    async def spawn(
        self,
        spec: SubagentSpec,
        *,
        parent_run_id: str,
        parent_session_id: str,
        owner_id: str,
        current_depth: int = 0,
    ) -> SubagentHandle:
        """Spawn a child subagent in an isolated child scope with enforced depth limits."""
        effective_max_depth = min(spec.max_depth, self._config.max_depth)
        next_depth = current_depth + 1
        if next_depth > effective_max_depth:
            raise SubagentDepthError(
                f'Subagent depth {next_depth} exceeds max_depth={effective_max_depth}'
            )

        subagent_run_id = f'sub-{uuid.uuid4().hex[:12]}'
        child_session_id = f'{parent_session_id}:sub:{subagent_run_id}'
        stripped = self._stripped_names(spec)
        child_ctx, owner_scope_ctx = self._create_child_contexts(owner_id, child_session_id, stripped)

        step_budget = int(spec.metadata.get('max_steps', self._config.default_step_budget))
        token_budget = int(spec.metadata.get('max_tokens', self._config.default_token_budget))
        child_loop = self._resolve_child_loop(child_ctx, spec, step_budget)

        messages = _build_initial_messages(spec)
        record = _SubagentRecord(
            subagent_run_id=subagent_run_id,
            parent_run_id=parent_run_id,
            parent_session_id=parent_session_id,
            session_id=child_session_id,
            owner_id=owner_id,
            depth=next_depth,
            spec=spec,
            status='queued',
            child_ctx=child_ctx,
            owner_scope_ctx=owner_scope_ctx,
            child_loop=child_loop,
            history=list(messages),
        )
        self._records[subagent_run_id] = record
        self._run_depths[subagent_run_id] = next_depth
        record.task = asyncio.create_task(
            self._run_subagent_task(record, messages=messages, token_budget=token_budget)
        )
        return SubagentHandle(
            subagent_run_id=subagent_run_id,
            parent_run_id=parent_run_id,
            session_id=child_session_id,
            depth=next_depth,
            status=record.status,
        )

    async def _run_subagent_task(
        self,
        record: _SubagentRecord,
        *,
        messages: tuple[ChatMessage, ...],
        token_budget: int,
    ) -> SubagentResult:
        assert record.child_ctx is not None
        assert record.child_loop is not None
        timeout_s = record.spec.timeout_s if record.spec.timeout_s > 0 else self._config.default_timeout_s
        try:
            async with self._semaphore:
                if record.status == 'cancelled':
                    return SubagentResult(
                        subagent_run_id=record.subagent_run_id,
                        status='cancelled',
                        error='Cancelled before start',
                    )
                result = await asyncio.wait_for(
                    self._execute_child_run(record, messages=messages, token_budget=token_budget),
                    timeout=timeout_s,
                )
        except TimeoutError:
            await self._cancel_child_loop(record, reason='subagent_timeout')
            result = SubagentResult(
                subagent_run_id=record.subagent_run_id,
                status='failed',
                error=f'Subagent timed out after {timeout_s}s',
            )
        except asyncio.CancelledError:
            await self._cancel_child_loop(record, reason='subagent_cancelled')
            result = SubagentResult(
                subagent_run_id=record.subagent_run_id,
                status='cancelled',
                error='Subagent cancelled',
            )
        except Exception as exc:
            result = SubagentResult(
                subagent_run_id=record.subagent_run_id,
                status='failed',
                error=f'{type(exc).__name__}: {exc}',
            )

        record.status = result.status
        record.output_text = result.output_text
        record.error = result.error
        record.done_event.set()
        if result.output_text:
            record.history.append(ChatMessage(role='assistant', content=result.output_text))
        if record.spec.background:
            await self._notify_parent_wakeup(record, result)
        return result

    async def _execute_child_run(
        self,
        record: _SubagentRecord,
        *,
        messages: tuple[ChatMessage, ...],
        token_budget: int,
    ) -> SubagentResult:
        assert record.child_ctx is not None
        assert record.child_loop is not None
        budget_exceeded: str | None = None

        def _on_post_step(post_payload: Mapping[str, Any]) -> None:
            nonlocal budget_exceeded
            if str(post_payload.get('run_id', '')) != record.subagent_run_id:
                return
            record.tokens_used += _compute_usage_tokens(post_payload.get('usage'), post_payload.get('checkpoint'))
            if record.tokens_used > token_budget:
                budget_exceeded = f'Subagent token budget exceeded ({record.tokens_used} > {token_budget})'
                raise SubagentBudgetError(budget_exceeded)

        unsub = record.child_ctx.events.on('agent/post-step', _on_post_step)
        try:
            binding = RunBinding(
                engine_type='harness.loop',
                engine_version='v1',
                engine_run_id=record.subagent_run_id,
                engine_thread_id=record.session_id,
                tool_contract_version='auto',
                skill_snapshot_version='auto',
            )
            req = StartRunRequest(
                run_id=record.subagent_run_id,
                session_id=record.session_id,
                owner_id=record.owner_id,
                messages=messages,
                idempotency_key=f'subagent:{record.subagent_run_id}:{len(messages)}',
                binding=binding,
                model=record.spec.model,
                metadata={
                    'parent_run_id': record.parent_run_id,
                    'subagent_depth': record.depth,
                    'stripped_tools': sorted(self._stripped_names(record.spec)),
                    **dict(record.spec.metadata),
                },
            )
            record.status = 'running'
            await record.child_loop.start(req)
            collected_events: list[TurnEvent] = []
            async for item in record.child_loop.stream(record.subagent_run_id, owner_id=record.owner_id):
                if isinstance(item, TurnEvent):
                    collected_events.append(item)

            final_status = await record.child_loop.get_status(record.subagent_run_id, owner_id=record.owner_id)
            state: RunState = final_status.status if final_status is not None else 'completed'
            err = budget_exceeded or (final_status.error if final_status is not None else None)
            if budget_exceeded:
                state = 'failed'
            output_text = _extract_output_from_events(collected_events)
            return SubagentResult(
                subagent_run_id=record.subagent_run_id,
                status=state,
                output_text=output_text,
                error=err,
            )
        finally:
            unsub()

    async def _cancel_child_loop(self, record: _SubagentRecord, *, reason: str) -> None:
        if record.child_loop is None:
            return
        try:
            await record.child_loop.cancel(record.subagent_run_id, owner_id=record.owner_id, reason=reason)
        except Exception:
            pass

    async def _notify_parent_wakeup(self, record: _SubagentRecord, result: SubagentResult) -> None:
        note = {
            'subagent_run_id': record.subagent_run_id,
            'parent_run_id': record.parent_run_id,
            'parent_session_id': record.parent_session_id,
            'session_id': record.session_id,
            'owner_id': record.owner_id,
            'depth': record.depth,
            'status': result.status,
            'output_text': result.output_text,
            'error': result.error,
        }
        self._pending_wakeups.setdefault(record.parent_run_id, []).append(note)
        self._session_wakeups.setdefault(record.parent_session_id, []).append(note)

        storage: StorageService | None = self._ctx.try_get(STORAGE_SERVICE)
        if storage is not None:
            try:
                parent_status = await storage.get_run_status(record.parent_run_id)
                if parent_status is not None:
                    ev = await storage.append_event(
                        record.parent_run_id,
                        session_id=parent_status.session_id,
                        kind='subagent.completed',
                        payload=note,
                    )
                    self._ctx.events.emit('session/event', ev)
            except Exception as exc:
                if type(exc).__name__ not in ('RunNotFoundError', 'StorageAccessError'):
                    raise

        self._ctx.events.emit('subagent/completed', note)
        self._ctx.events.emit('subagent/wakeup', note)

    async def await_result(self, subagent_run_id: str, *, owner_id: str) -> SubagentResult:
        """Wait for a child subagent to reach a terminal state and return its output."""
        record = self._get_owned_record(subagent_run_id, owner_id)
        if record.task is not None:
            return await record.task
        await record.done_event.wait()
        return SubagentResult(
            subagent_run_id=record.subagent_run_id,
            status=record.status,
            output_text=record.output_text,
            error=record.error,
        )

    async def cancel(self, subagent_run_id: str, *, owner_id: str) -> bool:
        """Cancel a running child subagent and dispose its child session."""
        record = self._get_owned_record(subagent_run_id, owner_id)
        if record.status in _TERMINAL_STATES:
            return False
        record.status = 'cancelled'
        await self._cancel_child_loop(record, reason='killed_by_parent')
        if record.task is not None and not record.task.done():
            record.task.cancel()
            await asyncio.gather(record.task, return_exceptions=True)
        await self._dispose_record_contexts(record)
        record.done_event.set()
        return True

    async def _dispose_record_contexts(self, record: _SubagentRecord) -> None:
        if record.child_ctx is not None:
            ctx = record.child_ctx
            record.child_ctx = None
            await ctx.dispose()
        if record.owner_scope_ctx is not None:
            octx = record.owner_scope_ctx
            record.owner_scope_ctx = None
            await octx.dispose()

    async def send_message(self, subagent_run_id: str, *, owner_id: str, message: str) -> SubagentResult:
        """Deliver a follow-up prompt to a child subagent session and await the next turn."""
        record = self._get_owned_record(subagent_run_id, owner_id)
        if record.status == 'cancelled':
            raise RuntimeError(f'Subagent {subagent_run_id!r} has been cancelled')
        if record.task is not None and not record.task.done():
            await record.task
        if record.child_ctx is None or record.child_ctx.scope.disposed:
            stripped = self._stripped_names(record.spec)
            record.child_ctx, record.owner_scope_ctx = self._create_child_contexts(
                owner_id, record.session_id, stripped
            )
            step_budget = int(record.spec.metadata.get('max_steps', self._config.default_step_budget))
            record.child_loop = self._resolve_child_loop(record.child_ctx, record.spec, step_budget)

        follow_run_id = f'sub-{uuid.uuid4().hex[:12]}'
        record.history.append(ChatMessage(role='user', content=message))
        record.subagent_run_id = follow_run_id
        self._records[follow_run_id] = record
        self._run_depths[follow_run_id] = record.depth
        record.done_event = asyncio.Event()
        token_budget = int(record.spec.metadata.get('max_tokens', self._config.default_token_budget))
        record.task = asyncio.create_task(
            self._run_subagent_task(record, messages=tuple(record.history), token_budget=token_budget)
        )
        return await record.task

    def list_subagents(
        self,
        *,
        owner_id: str,
        parent_run_id: str | None = None,
        session_id: str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """List owner-scoped subagent records."""
        seen_ids: set[str] = set()
        items: list[dict[str, Any]] = []
        for sub_id, rec in self._records.items():
            if rec.owner_id != owner_id or rec.subagent_run_id != sub_id or sub_id in seen_ids:
                continue
            if parent_run_id and rec.parent_run_id != parent_run_id:
                continue
            if session_id and rec.parent_session_id != session_id and rec.session_id != session_id:
                continue
            seen_ids.add(sub_id)
            items.append(
                {
                    'subagent_run_id': rec.subagent_run_id,
                    'parent_run_id': rec.parent_run_id,
                    'session_id': rec.session_id,
                    'depth': rec.depth,
                    'status': rec.status,
                    'background': rec.spec.background,
                    'output_text': rec.output_text,
                    'error': rec.error,
                }
            )
        return tuple(items)

    def current_depth_for_run(self, run_id: str) -> int:
        """Return nesting depth for ``run_id`` (0 for top-level runs)."""
        return self._run_depths.get(run_id, 0)

    async def on_turn_aborting(self, payload: Mapping[str, Any]) -> None:
        """Cascade cancellation to all active child subagents when parent run aborts."""
        parent_run_id = str(payload.get('run_id', ''))
        owner_id = str(payload.get('owner_id', ''))
        if not parent_run_id:
            return
        targets = [
            rec
            for rec in list(self._records.values())
            if rec.parent_run_id == parent_run_id and rec.status not in _TERMINAL_STATES
        ]
        for rec in targets:
            effective_owner = owner_id or rec.owner_id
            await self.cancel(rec.subagent_run_id, owner_id=effective_owner)

    async def on_turn_stopping(self, stop_ctx: Mapping[str, Any]) -> dict[str, Any] | None:
        """Inject completed background subagent notifications as reactive wakeup follow-up turns."""
        run_id = str(stop_ctx.get('run_id', ''))
        session_id = str(stop_ctx.get('session_id', ''))
        owner_id = str(stop_ctx.get('owner_id', ''))
        notes = [n for n in self._pending_wakeups.pop(run_id, []) if n['owner_id'] == owner_id]
        if session_id and session_id in self._session_wakeups:
            remaining: list[dict[str, Any]] = []
            for note in self._session_wakeups[session_id]:
                if note['owner_id'] == owner_id and note not in notes:
                    notes.append(note)
                elif note not in notes:
                    remaining.append(note)
            if remaining:
                self._session_wakeups[session_id] = remaining
            else:
                self._session_wakeups.pop(session_id, None)
        if not notes:
            return None
        lines = ['[Background subagent wakeup notification]']
        for note in notes:
            summary = note['output_text'] or note['error'] or ''
            lines.append(f"- {note['subagent_run_id']} ({note['status']}): {summary}")
        return {'follow_up_messages': [ChatMessage(role='user', content='\n'.join(lines))]}

    async def dispose(self) -> None:
        """Cancel all active subagent tasks and dispose child contexts on plugin teardown."""
        for rec in list(self._records.values()):
            if rec.task is not None and not rec.task.done():
                rec.task.cancel()
                await asyncio.gather(rec.task, return_exceptions=True)
            await self._dispose_record_contexts(rec)


assert isinstance(DefaultSubagentService(None, SubagentsConfig()), SubagentService)  # type: ignore[arg-type]
