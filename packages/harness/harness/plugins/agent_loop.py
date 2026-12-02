"""Concrete AgentLoopService plugin driving Session -> Turn -> Step with durable replay and leases."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.plugins.models import deterministic_dumps
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.approval import ApprovalResolution
from harness.seams.execution import ExecutionPolicy
from harness.seams.model import MODEL_SERVICE, ModelRequest, ModelService, ModelUsage
from harness.seams.prompt import PROMPT_SERVICE, PromptService
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService
from harness.seams.types import (
    ArtifactRef,
    ChatMessage,
    Checkpoint,
    ContentBlock,
    ConversationEngineBinding,
    EventPage,
    LeaseRecord,
    RunBinding,
    RunState,
    RunStatus,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    TurnEvent,
)

if TYPE_CHECKING:
    from harness.kernel.context import Context

_TERMINAL_OR_PAUSED_STATES: frozenset[RunState] = frozenset(
    {'completed', 'failed', 'cancelled', 'waiting_approval', 'waiting_user_input', 'quarantined'}
)
_RESUMABLE_STATES: frozenset[RunState] = frozenset(
    {'waiting_approval', 'waiting_user_input', 'recovering', 'queued'}
)
_HARD_MAX_PREP_CHARS = 95_000
_HARD_MAX_WIRE_CHARS = 100_000
_HARD_MAX_WIRE_BYTES = 380_000


class AgentLoopError(RuntimeError):
    """Base error raised by AgentLoopRuntime."""


class RunStateConflictError(AgentLoopError):
    """Raised when cancel/resume is requested on an incompatible run state."""


@dataclass(frozen=True, slots=True)
class AgentLoopConfig:
    """Configuration for AgentLoopPlugin."""

    max_steps: int = 40
    lease_ttl_seconds: int = 90
    heartbeat_interval_s: float = 20.0
    default_model: str = 'gpt-4o-mini'
    default_tool_output_budget_chars: int = 24_000
    engine_type: str | None = None
    engine_version: str | None = None


def _resolve_config(config: Any) -> AgentLoopConfig:
    if config is None:
        return AgentLoopConfig()
    if isinstance(config, AgentLoopConfig):
        return config
    if isinstance(config, Mapping):
        return AgentLoopConfig(
            max_steps=int(config.get('max_steps', 40)),
            lease_ttl_seconds=int(config.get('lease_ttl_seconds', 90)),
            heartbeat_interval_s=float(config.get('heartbeat_interval_s', 20.0)),
            default_model=str(config.get('default_model', 'gpt-4o-mini')),
            default_tool_output_budget_chars=int(config.get('default_tool_output_budget_chars', 24_000)),
            engine_type=config.get('engine_type'),
            engine_version=config.get('engine_version'),
        )
    raise TypeError(f'Unsupported AgentLoopPlugin config: {type(config).__name__}')


def _sha256_json(value: Any) -> str:
    return f'sha256:{hashlib.sha256(deterministic_dumps(value).encode("utf-8")).hexdigest()}'


def _serialize_block(block: ContentBlock) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {'type': 'text', 'text': block.text}
    if isinstance(block, ThinkingBlock):
        return {'type': 'thinking', 'thinking': block.thinking, 'signature': block.signature}
    if isinstance(block, ToolCallBlock):
        return {'type': 'tool_call', 'call_id': block.call_id, 'name': block.name, 'arguments': dict(block.arguments)}
    data: dict[str, Any] = {
        'type': 'tool_result',
        'call_id': block.call_id,
        'name': block.name,
        'content': block.content if isinstance(block.content, str) else [_serialize_block(b) for b in block.content],
        'is_error': block.is_error,
    }
    if block.artifact_ref is not None:
        data['artifact_ref'] = {
            'artifact_id': block.artifact_ref.artifact_id,
            'sha256': block.artifact_ref.sha256,
            'size_bytes': block.artifact_ref.size_bytes,
            'owner_id': block.artifact_ref.owner_id,
            'content_type': block.artifact_ref.content_type,
        }
    return data


def _deserialize_block(raw: Mapping[str, Any]) -> ContentBlock:
    btype = raw.get('type')
    if btype == 'text':
        return TextBlock(text=str(raw.get('text', '')))
    if btype == 'thinking':
        return ThinkingBlock(thinking=str(raw.get('thinking', '')), signature=raw.get('signature'))
    if btype == 'tool_call':
        return ToolCallBlock(
            call_id=str(raw['call_id']),
            name=str(raw['name']),
            arguments=dict(raw.get('arguments') or {}),
        )
    content = raw.get('content', '')
    if isinstance(content, list):
        content = tuple(_deserialize_block(item) for item in content)
    art_raw = raw.get('artifact_ref')
    art_ref = (
        ArtifactRef(
            artifact_id=str(art_raw['artifact_id']),
            sha256=str(art_raw['sha256']),
            size_bytes=int(art_raw['size_bytes']),
            owner_id=str(art_raw['owner_id']),
            content_type=str(art_raw.get('content_type', 'text/plain; charset=utf-8')),
        )
        if isinstance(art_raw, Mapping)
        else None
    )
    return ToolResultBlock(
        call_id=str(raw['call_id']),
        name=str(raw['name']),
        content=content,
        is_error=bool(raw.get('is_error', False)),
        artifact_ref=art_ref,
    )


def _serialize_message(msg: ChatMessage) -> dict[str, Any]:
    content: Any = msg.content if isinstance(msg.content, str) else [_serialize_block(b) for b in msg.content]
    return {'role': msg.role, 'content': content, 'name': msg.name, 'metadata': dict(msg.metadata)}


def _deserialize_message(raw: Mapping[str, Any]) -> ChatMessage:
    content = raw.get('content', '')
    if isinstance(content, list):
        content = tuple(_deserialize_block(item) for item in content)
    return ChatMessage(
        role=raw['role'],
        content=content,
        name=raw.get('name'),
        metadata=dict(raw.get('metadata') or {}),
    )


def _tool_def_to_schema(defn: ToolDefinition) -> dict[str, Any]:
    return {
        'name': defn.name,
        'description': defn.description,
        'parameters': dict(defn.parameters_schema),
        'read_only': defn.read_only,
        'idempotent': defn.idempotent,
        'requires_approval': defn.requires_approval,
    }


def compute_contract_versions(
    *,
    tools: Sequence[ToolDefinition],
    messages: Sequence[ChatMessage],
    skill_versions: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Compute SHA-256 tool_contract_version and skill_snapshot_version digests."""
    tool_payload = [
        {
            'name': t.name,
            'description': t.description,
            'parameters_schema': dict(t.parameters_schema),
            'read_only': t.read_only,
            'idempotent': t.idempotent,
            'requires_approval': t.requires_approval,
        }
        for t in sorted(tools, key=lambda item: item.name)
    ]
    sys_payload = [
        _serialize_message(m) for m in messages if m.role in ('system', 'developer')
    ]
    skill_payload = {'instructions': sys_payload, 'pinned_skills': dict(skill_versions or {})}
    return _sha256_json(tool_payload), _sha256_json(skill_payload)


def _compute_request_hash(request: StartRunRequest, binding: RunBinding) -> str:
    return _sha256_json(
        {
            'session_id': request.session_id,
            'owner_id': request.owner_id,
            'model': request.model,
            'binding': {
                'engine_type': binding.engine_type,
                'engine_version': binding.engine_version,
                'engine_thread_id': binding.engine_thread_id,
                'tool_contract_version': binding.tool_contract_version,
                'skill_snapshot_version': binding.skill_snapshot_version,
            },
            'messages': [_serialize_message(m) for m in request.messages],
            'metadata': dict(request.metadata),
        }
    )


def _is_pause_exception(exc: BaseException) -> str | None:
    state = getattr(exc, 'pause_state', None)
    if state in ('waiting_approval', 'waiting_user_input'):
        return str(state)
    name = type(exc).__name__
    if name == 'ToolApprovalRequiredError':
        return 'waiting_approval'
    if name == 'UserInputRequiredError':
        return 'waiting_user_input'
    return None


def _is_quarantine_exception(exc: BaseException) -> bool:
    if getattr(exc, 'is_quarantined', False):
        return True
    name = type(exc).__name__
    return name in ('ToolOutcomeUnknownError', 'QuarantinedInvocationError')


def _build_remaining_budget_chars(messages: Sequence[ChatMessage]) -> int:
    used = sum(len(deterministic_dumps(_serialize_message(m))) for m in messages)
    remaining = max(1_000, min(24_000, (_HARD_MAX_PREP_CHARS - used) // 2))
    return remaining


async def _next_chunk_or_cancel(stream_iter: AsyncIterator[Any], cancel_evt: asyncio.Event) -> Any:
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


def _group_tool_batches(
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


def _extract_approvals(resolution: Mapping[str, Any] | None, paused_call_id: str | None) -> dict[str, Any]:
    if not resolution:
        return {}
    approvals: dict[str, Any] = {}
    raw_map = resolution.get('approvals') or resolution.get('approval_resolutions')
    if isinstance(raw_map, Mapping):
        for cid, val in raw_map.items():
            approvals[str(cid)] = val
    target_id = resolution.get('call_id') or paused_call_id
    if target_id and 'approved' in resolution:
        approvals[str(target_id)] = ApprovalResolution(
            request_id=str(resolution.get('request_id', target_id)),
            approved=bool(resolution['approved']),
            approver_id=str(resolution.get('approver_id', 'principal')),
            reason=str(resolution.get('reason', '')),
        )
    return approvals


def _resolve_execution_policy(metadata: Mapping[str, Any]) -> ExecutionPolicy | None:
    raw = metadata.get('policy')
    if isinstance(raw, ExecutionPolicy):
        return raw
    if isinstance(raw, Mapping):
        return ExecutionPolicy(
            mode=raw.get('mode', 'read-only'),
            root=str(raw.get('root', '.')),
            timeout_s=float(raw.get('timeout_s', 30.0)),
            allow_network=bool(raw.get('allow_network', False)),
            allowed_commands=tuple(raw.get('allowed_commands', ())),
        )
    return None


@dataclass
class _RunExecutionState:
    run_id: str
    session_id: str
    owner_id: str
    binding: RunBinding
    model: str
    messages: list[ChatMessage]
    step: int
    checkpoint_version: int
    metadata: dict[str, Any]
    pending_tool_calls: list[ToolCallBlock]
    completed_step_results: list[ToolResultBlock]
    approvals: dict[str, Any]
    turn_seq_ranges: list[tuple[int, int]]


class AgentLoopRuntime(AgentLoopService):
    """Concrete AgentLoopService orchestrating durable runs, hooks, leases, and replay."""

    def __init__(self, ctx: Context, config: AgentLoopConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._instance_id = uuid.uuid4().hex[:12]
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_signals: dict[str, asyncio.Event] = {}
        self._stream_waiters: dict[str, set[asyncio.Event]] = {}
        self._start_lock = asyncio.Lock()

    def _storage(self) -> StorageService:
        return self._ctx.get(STORAGE_SERVICE)

    def _notify_waiters(self, run_id: str) -> None:
        for evt in list(self._stream_waiters.get(run_id, ())):
            evt.set()

    async def _persist_and_publish(
        self,
        run_ctx: Context,
        *,
        run_id: str,
        session_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnEvent:
        storage = self._storage()
        event = await storage.append_event(
            run_id,
            session_id=session_id,
            kind=kind,
            payload=payload,
        )
        run_ctx.events.emit('session/event', event)
        self._notify_waiters(run_id)
        return event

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
        request_hash = _compute_request_hash(request, effective_binding)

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
            state = _RunExecutionState(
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

    def _launch_task(self, state: _RunExecutionState, lease: LeaseRecord) -> None:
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
        storage = self._storage()
        cursor = after_sequence
        waiter = asyncio.Event()
        self._stream_waiters.setdefault(run_id, set()).add(waiter)
        try:
            while True:
                waiter.clear()
                page = await storage.list_events(run_id, after_sequence=cursor, limit=limit, owner_id=owner_id)
                if page.gap_detected or page.snapshot_required:
                    yield page
                    return
                if page.events:
                    for event in page.events:
                        if event.sequence > cursor:
                            yield event
                            cursor = event.sequence
                    continue

                status = await storage.get_run_status(run_id, owner_id=owner_id)
                if status is None:
                    return
                if status.status in _TERMINAL_OR_PAUSED_STATES and cursor >= status.latest_sequence:
                    return
                await waiter.wait()
        finally:
            bucket = self._stream_waiters.get(run_id)
            if bucket is not None:
                bucket.discard(waiter)
                if not bucket:
                    self._stream_waiters.pop(run_id, None)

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
        state = self._restore_state_from_checkpoint(current, checkpoint, resolution)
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

    def _restore_state_from_checkpoint(
        self,
        current: RunStatus,
        checkpoint: Checkpoint | None,
        resolution: Mapping[str, Any] | None,
    ) -> _RunExecutionState:
        cp_state = dict(checkpoint.state) if checkpoint is not None else {}
        messages = [_deserialize_message(m) for m in cp_state.get('messages', ())]
        pending = [
            ToolCallBlock(
                call_id=str(tc['call_id']),
                name=str(tc['name']),
                arguments=dict(tc.get('arguments') or {}),
            )
            for tc in cp_state.get('pending_tool_calls', ())
        ]
        completed_results = [
            _deserialize_block(item) for item in cp_state.get('completed_step_results', ())
        ]
        paused_call_id = cp_state.get('paused_call_id')
        approvals = _extract_approvals(resolution, paused_call_id)

        if current.status == 'waiting_user_input' and paused_call_id:
            pending = [tc for tc in pending if tc.call_id != paused_call_id]
            answer = ''
            if resolution:
                answer = str(resolution.get('answer', resolution.get('input', resolution.get('text', ''))))
            completed_results.append(
                ToolResultBlock(call_id=str(paused_call_id), name='ask_user', content=answer, is_error=False)
            )
            if not pending:
                messages.append(ChatMessage(role='tool', content=tuple(completed_results)))
                completed_results = []

        return _RunExecutionState(
            run_id=current.run_id,
            session_id=current.session_id,
            owner_id=current.owner_id,
            binding=current.binding,
            model=str(cp_state.get('model') or self._config.default_model),
            messages=messages,
            step=int(cp_state.get('step', 0)),
            checkpoint_version=current.checkpoint_version,
            metadata=dict(cp_state.get('metadata') or {}),
            pending_tool_calls=pending,
            completed_step_results=[r for r in completed_results if isinstance(r, ToolResultBlock)],
            approvals=approvals,
            turn_seq_ranges=[tuple(pair) for pair in cp_state.get('turn_seq_ranges', ())],  # type: ignore[misc]
        )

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
        state: _RunExecutionState,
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
        state: _RunExecutionState,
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
        turn_start_seq = (await storage.get_run_status(state.run_id))  # type: ignore[assignment]
        start_seq = (turn_start_seq.latest_sequence if turn_start_seq else 0) + 1

        if state.pending_tool_calls:
            paused = await self._process_step_tools(
                run_ctx, state, lease, cancel_evt, state.pending_tool_calls
            )
            if paused:
                return

        while state.step < self._config.max_steps:
            if await self._check_cancelled(state.run_id, cancel_evt):
                await self._finalize_cancelled(run_ctx, state, lease, 'cancelled_before_step')
                return

            state.step += 1
            text, thinking, tool_calls, usage = await self._run_model_step(run_ctx, state, cancel_evt)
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
                paused = await self._process_step_tools(run_ctx, state, lease, cancel_evt, tool_calls)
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

    async def _record_turn_range(self, state: _RunExecutionState, start_seq: int) -> None:
        status = await self._storage().get_run_status(state.run_id)
        if status is not None and status.latest_sequence >= start_seq:
            state.turn_seq_ranges.append((start_seq, status.latest_sequence))

    async def _check_cancelled(self, run_id: str, cancel_evt: asyncio.Event) -> bool:
        if cancel_evt.is_set():
            return True
        status = await self._storage().get_run_status(run_id)
        return bool(status is not None and status.cancel_requested)

    async def _run_model_step(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        cancel_evt: asyncio.Event,
    ) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
        model_service = self._ctx.get(MODEL_SERVICE)
        tool_service = self._ctx.try_get(TOOL_SERVICE)
        tool_defs = tool_service.list_schemas() if tool_service is not None else ()
        tool_schemas = [_tool_def_to_schema(d) for d in tool_defs]
        prompt_service = self._ctx.try_get(PROMPT_SERVICE)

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
                'policy': _resolve_execution_policy(state.metadata),
                'budget_chars': _HARD_MAX_PREP_CHARS,
                'max_wire_chars': _HARD_MAX_WIRE_CHARS,
                'max_wire_bytes': _HARD_MAX_WIRE_BYTES,
                'metadata': {**state.metadata, 'turn_seq_ranges': list(state.turn_seq_ranges)},
            }

            try:
                return await self._dispatch_pre_step_and_stream(
                    run_ctx, state, pre_step_payload, model_service, prompt_service, cancel_evt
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
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        pre_step_payload: dict[str, Any],
        model_service: ModelService,
        prompt_service: PromptService | None,
        cancel_evt: asyncio.Event,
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
                return await self._consume_model_stream(
                    run_ctx, state, verified['request'], model_service, cancel_evt
                )

            return await run_ctx.events.waterfall('model/pre-send', pre_send_payload, _send_terminal)

        return await run_ctx.events.waterfall('agent/pre-step', pre_step_payload, _pre_step_terminal)

    async def _consume_model_stream(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        request: ModelRequest,
        model_service: ModelService,
        cancel_evt: asyncio.Event,
    ) -> tuple[str, str, list[ToolCallBlock], ModelUsage | None]:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[ToolCallBlock] = []
        usage: ModelUsage | None = None

        stream_iter = aiter(model_service.stream(request))
        try:
            while True:
                chunk = await _next_chunk_or_cancel(stream_iter, cancel_evt)
                if chunk is None:
                    break
                if await self._check_cancelled(state.run_id, cancel_evt):
                    raise asyncio.CancelledError()
                if chunk.delta_thinking:
                    thinking_parts.append(chunk.delta_thinking)
                    await self._persist_and_publish(
                        run_ctx,
                        run_id=state.run_id,
                        session_id=state.session_id,
                        kind='assistant/thinking_delta',
                        payload={'step': state.step, 'delta': chunk.delta_thinking},
                    )
                if chunk.delta_text:
                    text_parts.append(chunk.delta_text)
                    await self._persist_and_publish(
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

    async def _process_step_tools(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        lease: LeaseRecord,
        cancel_evt: asyncio.Event,
        tool_calls: Sequence[ToolCallBlock],
    ) -> bool:
        """Execute tool calls (concurrent read-only, sequential mutating); return True if paused."""
        tool_service = self._ctx.get(TOOL_SERVICE)
        all_results = list(state.completed_step_results)
        remaining = list(tool_calls)

        for is_concurrent, batch in _group_tool_batches(remaining, tool_service):
            if await self._check_cancelled(state.run_id, cancel_evt):
                await self._finalize_cancelled(run_ctx, state, lease, 'cancelled_before_tools')
                return True

            if is_concurrent and len(batch) > 1:
                results, paused = await self._run_concurrent_batch(
                    run_ctx, state, lease, batch, remaining, all_results
                )
            else:
                results, paused = await self._run_sequential_batch(
                    run_ctx, state, lease, batch, remaining, all_results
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
        state: _RunExecutionState,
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
            'remaining_budget_chars': _build_remaining_budget_chars(state.messages),
        }
        exec_ctx = ToolExecutionContext(
            run_id=state.run_id,
            session_id=state.session_id,
            call_id=call.call_id,
            principal=principal,
            policy=_resolve_execution_policy(state.metadata),
            metadata=meta,
        )
        return await tool_service.invoke(call.name, call.arguments, exec_ctx)

    async def _emit_tool_started(self, run_ctx: Context, state: _RunExecutionState, call: ToolCallBlock) -> None:
        await self._persist_and_publish(
            run_ctx,
            run_id=state.run_id,
            session_id=state.session_id,
            kind='tool/call_started',
            payload={'step': state.step, 'call_id': call.call_id, 'tool_name': call.name},
        )

    async def _emit_tool_finished(
        self, run_ctx: Context, state: _RunExecutionState, call: ToolCallBlock, result: ToolResultBlock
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
        run_ctx: Context,
        state: _RunExecutionState,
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
                    run_ctx, state, lease, call, remaining, completed_so_far + results, outcome
                )
                if paused:
                    return results, True
                raise outcome
            await self._emit_tool_finished(run_ctx, state, call, outcome)
            results.append(outcome)
        return results, False

    async def _run_sequential_batch(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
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
                    run_ctx, state, lease, call, remaining, completed_so_far + results, exc
                )
                if paused:
                    return results, True
                raise
        return results, False

    async def _handle_tool_exception(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        lease: LeaseRecord,
        call: ToolCallBlock,
        remaining: Sequence[ToolCallBlock],
        completed_results: Sequence[ToolResultBlock],
        exc: BaseException,
    ) -> bool:
        pause_state = _is_pause_exception(exc)
        if pause_state is not None:
            state.pending_tool_calls = list(remaining)
            state.completed_step_results = list(completed_results)
            await self._save_checkpoint(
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
            await self._storage().update_run_status(
                state.run_id,
                status=pause_state,  # type: ignore[arg-type]
                fencing_token=lease.fencing_token,
            )
            return True

        if _is_quarantine_exception(exc):
            await self._persist_and_publish(
                run_ctx,
                run_id=state.run_id,
                session_id=state.session_id,
                kind='run/quarantined',
                payload={'call_id': call.call_id, 'tool_name': call.name, 'error': str(exc)},
            )
            await self._storage().update_run_status(
                state.run_id,
                status='quarantined',
                error=str(exc),
                fencing_token=lease.fencing_token,
            )
            return True
        return False

    async def _save_checkpoint(
        self,
        state: _RunExecutionState,
        *,
        paused_call_id: str | None = None,
        paused_reason: str | None = None,
    ) -> Checkpoint:
        storage = self._storage()
        status = await storage.get_run_status(state.run_id)
        seq = status.latest_sequence if status is not None else 0
        state.checkpoint_version += 1
        cp = Checkpoint(
            run_id=state.run_id,
            session_id=state.session_id,
            version=state.checkpoint_version,
            sequence=seq,
            binding=state.binding,
            state={
                'model': state.model,
                'step': state.step,
                'messages': [_serialize_message(m) for m in state.messages],
                'pending_tool_calls': [
                    {'call_id': tc.call_id, 'name': tc.name, 'arguments': dict(tc.arguments)}
                    for tc in state.pending_tool_calls
                ],
                'completed_step_results': [_serialize_block(r) for r in state.completed_step_results],
                'paused_call_id': paused_call_id,
                'paused_reason': paused_reason,
                'metadata': dict(state.metadata),
                'turn_seq_ranges': [list(pair) for pair in state.turn_seq_ranges],
            },
        )
        return await storage.save_checkpoint(cp)

    async def _save_and_emit_post_step(
        self,
        run_ctx: Context,
        state: _RunExecutionState,
        usage: ModelUsage | None,
        tool_calls: Sequence[ToolCallBlock],
    ) -> None:
        checkpoint = await self._save_checkpoint(state)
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
        state: _RunExecutionState,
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
        state: _RunExecutionState,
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
        state: _RunExecutionState,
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


class AgentLoopPlugin:
    """Plugin mounting AgentLoopRuntime onto Context under AGENT_LOOP_SERVICE."""

    name: str = 'agent-loop'
    inject: Sequence[ServiceKey[Any]] = (STORAGE_SERVICE, MODEL_SERVICE)
    optional: Sequence[ServiceKey[Any]] = (TOOL_SERVICE, PROMPT_SERVICE, SKILL_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount AgentLoopRuntime, bind scope disposer, and provide AGENT_LOOP_SERVICE."""
        resolved = _resolve_config(config)
        runtime = AgentLoopRuntime(ctx, resolved)
        ctx.scope.effect(runtime.dispose)
        ctx.provide(AGENT_LOOP_SERVICE, runtime)
