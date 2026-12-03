"""Subagent orchestration plugin with SessionContext isolation, depth limits, and memory stripping."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harness.plugins.agent_loop.config import AgentLoopConfig
from harness.plugins.agent_loop.runtime import AgentLoopRuntime
from harness.plugins.models import count_content_tokens
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.model import MODEL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.subagents import (
    SUBAGENT_SERVICE,
    SubagentHandle,
    SubagentResult,
    SubagentService,
    SubagentSpec,
)
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolHandler, ToolService
from harness.seams.types import (
    ChatMessage,
    Principal,
    RunBinding,
    RunState,
    ToolResultBlock,
    TurnEvent,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

_MUTATING_MEMORY_TOOLS: frozenset[str] = frozenset(
    {'remember', 'forget', 'memory_write', 'memory_delete', 'save_memory', 'delete_memory'}
)
_TERMINAL_STATES: frozenset[RunState] = frozenset({'completed', 'failed', 'cancelled', 'quarantined'})


class SubagentDepthError(RuntimeError):
    """Raised when spawning a child subagent would exceed the allowed max_depth."""


class SubagentBudgetError(RuntimeError):
    """Raised when a subagent exceeds its per-subagent step or token budget."""


class SubagentsConfig(BaseModel):
    """Strict configuration schema for SubagentsPlugin."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    max_depth: int = Field(default=3, ge=0, le=16)
    max_concurrent: int = Field(default=4, ge=1, le=64)
    default_timeout_s: float = Field(default=300.0, gt=0.0)
    default_step_budget: int = Field(default=15, ge=1, le=200)
    default_token_budget: int = Field(default=32_000, ge=1)
    stripped_tools: tuple[str, ...] = ()
    default_model: str = 'gpt-4o-mini'

    @model_validator(mode='before')
    @classmethod
    def _coerce_none(cls, data: Any) -> Any:
        return {} if data is None else data


def _resolve_config(config: Any) -> SubagentsConfig:
    if config is None:
        return SubagentsConfig()
    if isinstance(config, SubagentsConfig):
        return config
    if isinstance(config, Mapping):
        return SubagentsConfig.model_validate(dict(config))
    raise TypeError(f'Unsupported SubagentsPlugin config: {type(config).__name__}')


def _is_stripped_tool(defn: ToolDefinition | None, name: str, stripped_names: frozenset[str]) -> bool:
    if name in stripped_names:
        return True
    if defn is not None and not defn.read_only and 'memory' in defn.name.lower():
        return True
    return False


class _FilteredToolService:
    """Scoped ToolService wrapper stripping mutating memory tools from child subagents."""

    def __init__(self, inner: ToolService, stripped_names: frozenset[str]) -> None:
        self._inner = inner
        self._stripped = stripped_names

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> Callable[[], None]:
        """Delegate registration to parent ToolService unless tool is stripped."""
        if _is_stripped_tool(definition, definition.name, self._stripped):
            return lambda: None
        return self._inner.register(definition, handler)

    def unregister(self, name: str) -> bool:
        """Delegate unregister to parent ToolService."""
        return self._inner.unregister(name)

    def get(self, name: str) -> ToolDefinition | None:
        """Return tool metadata if visible in this subagent scope."""
        defn = self._inner.get(name)
        if defn is None or _is_stripped_tool(defn, name, self._stripped):
            return None
        return defn

    def list_schemas(self) -> tuple[ToolDefinition, ...]:
        """Return non-stripped tool definitions for the subagent."""
        return tuple(
            defn for defn in self._inner.list_schemas() if not _is_stripped_tool(defn, defn.name, self._stripped)
        )

    async def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock:
        """Deny stripped tools fail-closed; delegate allowed tools."""
        defn = self._inner.get(name)
        if _is_stripped_tool(defn, name, self._stripped):
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=f'Denied: tool {name!r} is stripped from subagent tool set',
                is_error=True,
            )
        return await self._inner.invoke(name, arguments, ctx)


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


def _build_subagent_tool_specs(
    service: DefaultSubagentService,
    config: SubagentsConfig,
) -> tuple[tuple[ToolDefinition, ToolHandler], ...]:
    async def _spawn_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        background = bool(args.get('background', False))
        metadata: dict[str, Any] = {}
        if args.get('max_steps') is not None:
            metadata['max_steps'] = int(args['max_steps'])
        if args.get('max_tokens') is not None:
            metadata['max_tokens'] = int(args['max_tokens'])
        spec = SubagentSpec(
            task=str(args['task']),
            context=str(args.get('context') or ''),
            model=str(args['model']) if args.get('model') is not None else None,
            max_depth=int(args.get('max_depth', config.max_depth)),
            timeout_s=float(args.get('timeout_s', config.default_timeout_s)),
            background=background,
            metadata=metadata,
        )
        depth = service.current_depth_for_run(ctx.run_id)
        handle = await service.spawn(
            spec,
            parent_run_id=ctx.run_id,
            parent_session_id=ctx.session_id,
            owner_id=ctx.principal.user_id,
            current_depth=depth,
        )
        if background:
            return json.dumps(
                {
                    'subagent_run_id': handle.subagent_run_id,
                    'parent_run_id': handle.parent_run_id,
                    'session_id': handle.session_id,
                    'depth': handle.depth,
                    'status': handle.status,
                    'background': True,
                },
                ensure_ascii=False,
            )
        result = await service.await_result(handle.subagent_run_id, owner_id=ctx.principal.user_id)
        return json.dumps(
            {
                'subagent_run_id': result.subagent_run_id,
                'session_id': handle.session_id,
                'depth': handle.depth,
                'status': result.status,
                'output_text': result.output_text,
                'error': result.error,
                'background': False,
            },
            ensure_ascii=False,
        )

    async def _message_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        result = await service.send_message(
            str(args['subagent_run_id']),
            owner_id=ctx.principal.user_id,
            message=str(args['message']),
        )
        return json.dumps(
            {
                'subagent_run_id': result.subagent_run_id,
                'status': result.status,
                'output_text': result.output_text,
                'error': result.error,
            },
            ensure_ascii=False,
        )

    async def _list_subagents(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        items = service.list_subagents(
            owner_id=ctx.principal.user_id,
            parent_run_id=str(args['parent_run_id']) if args.get('parent_run_id') else None,
            session_id=str(args['session_id']) if args.get('session_id') else None,
        )
        return json.dumps(list(items), ensure_ascii=False)

    async def _kill_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        sub_id = str(args['subagent_run_id'])
        cancelled = await service.cancel(sub_id, owner_id=ctx.principal.user_id)
        return json.dumps({'subagent_run_id': sub_id, 'cancelled': cancelled}, ensure_ascii=False)

    return (
        (
            ToolDefinition(
                name='spawn_subagent',
                description='Spawn an isolated child subagent with bounded depth, budget, and stripped memory writes.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'task': {'type': 'string'},
                        'context': {'type': 'string'},
                        'model': {'type': 'string'},
                        'max_depth': {'type': 'integer', 'minimum': 0},
                        'timeout_s': {'type': 'number', 'exclusiveMinimum': 0},
                        'background': {'type': 'boolean'},
                        'max_steps': {'type': 'integer', 'minimum': 1},
                        'max_tokens': {'type': 'integer', 'minimum': 100},
                    },
                    'required': ['task'],
                },
                read_only=False,
                idempotent=False,
            ),
            _spawn_subagent,
        ),
        (
            ToolDefinition(
                name='message_subagent',
                description='Send a follow-up message to an existing subagent session.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'subagent_run_id': {'type': 'string'},
                        'message': {'type': 'string'},
                    },
                    'required': ['subagent_run_id', 'message'],
                },
                read_only=False,
                idempotent=False,
            ),
            _message_subagent,
        ),
        (
            ToolDefinition(
                name='list_subagents',
                description='List active and completed child subagents owned by the current principal.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'parent_run_id': {'type': 'string'},
                        'session_id': {'type': 'string'},
                    },
                },
                read_only=True,
                idempotent=True,
            ),
            _list_subagents,
        ),
        (
            ToolDefinition(
                name='kill_subagent',
                description='Cancel a running child subagent and dispose its isolated session.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'subagent_run_id': {'type': 'string'}},
                    'required': ['subagent_run_id'],
                },
                read_only=False,
                idempotent=True,
            ),
            _kill_subagent,
        ),
    )


class SubagentsPlugin:
    """Plugin providing SUBAGENT_SERVICE, isolated child spawning, cascading cancel, and tools."""

    name: str = 'subagents'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = SubagentsConfig

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DefaultSubagentService, abort/wakeup listeners, and subagent tools."""
        resolved = _resolve_config(config)
        service = DefaultSubagentService(ctx, resolved)
        ctx.scope.effect(service.dispose)
        ctx.provide(SUBAGENT_SERVICE, service)

        ctx.events.on('agent/turn-aborting', service.on_turn_aborting)
        ctx.events.on('agent/turn-stopping', service.on_turn_stopping)

        def _mount_tools(tool_ctx: Context) -> None:
            tools: ToolService = tool_ctx.get(TOOL_SERVICE)
            for definition, handler in _build_subagent_tool_specs(service, resolved):
                tool_ctx.scope.effect(tools.register(definition, handler))

        ctx.inject((TOOL_SERVICE,), _mount_tools, name='subagents-tools')


assert isinstance(DefaultSubagentService(None, SubagentsConfig()), SubagentService)  # type: ignore[arg-type]
