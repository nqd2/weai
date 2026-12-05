"""End-to-end tests for AgentLoopPlugin lifecycle, replay, quarantine, approvals, and concurrency."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

import pytest

from harness.kernel import Context
from harness.plugins.agent_loop.config import RunStateConflictError
from harness.plugins.agent_loop.plugin import AgentLoopPlugin
from harness.plugins.budget_compaction import BudgetCompactionPlugin
from harness.plugins.models import (
    ModelProviderError,
    ModelRetryConfig,
    ModelRetryPlugin,
    count_content_tokens,
    deterministic_dumps,
)
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    QuarantinedInvocationError,
)
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, StartRunRequest
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.prompt import PROMPT_SERVICE, PromptAssembly, PromptSection, PromptService
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolHandler, ToolService
from harness.seams.types import (
    ChatMessage,
    Checkpoint,
    ConversationEngineBinding,
    EventPage,
    RunBinding,
    ToolCallBlock,
    ToolResultBlock,
    TurnEvent,
)


class _ScriptedModelService(ModelService):
    def __init__(self, scripts: list[list[ModelStreamChunk] | BaseException]) -> None:
        self._scripts = list(scripts)
        self.requests: list[ModelRequest] = []

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        body = deterministic_dumps(
            {
                'model': request.model,
                'messages': [
                    {'role': m.role, 'content': str(m.content)}
                    for m in request.messages
                ],
                'tools': list(request.tools),
            }
        )
        return SerializedRequest(
            body_json=body,
            char_count=len(body),
            byte_count=len(body.encode('utf-8')),
            estimated_tokens=count_content_tokens(body, model=request.model),
        )

    def count_tokens(self, content: str | Sequence[ChatMessage], *, model: str | None = None) -> int:
        return count_content_tokens(content, model=model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        self.requests.append(request)
        if not self._scripts:
            yield ModelStreamChunk(delta_text='done', finish_reason='stop', usage=ModelUsage(1, 1, 2))
            return
        script = self._scripts.pop(0)
        if isinstance(script, BaseException):
            raise script
        for chunk in script:
            await asyncio.sleep(0)
            yield chunk


class _FakeToolService(ToolService):
    def __init__(self) -> None:
        self._tools: dict[str, tuple[ToolDefinition, ToolHandler]] = {}

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> Callable[[], None]:
        self._tools[definition.name] = (definition, handler)
        return lambda: self._tools.pop(definition.name, None)

    def unregister(self, name: str) -> bool:
        return self._tools.pop(name, None) is not None

    def get(self, name: str) -> ToolDefinition | None:
        pair = self._tools.get(name)
        return pair[0] if pair is not None else None

    def list_schemas(self) -> tuple[ToolDefinition, ...]:
        return tuple(defn for defn, _ in self._tools.values())

    async def invoke(self, name: str, arguments: Mapping[str, Any], ctx: ToolExecutionContext) -> ToolResultBlock:
        defn, handler = self._tools[name]
        raw = await handler(arguments, ctx)
        if isinstance(raw, ToolResultBlock):
            return raw
        return ToolResultBlock(call_id=ctx.call_id, name=defn.name, content=str(raw), is_error=False)


class _FakePromptService(PromptService):
    def __init__(self, text: str) -> None:
        self._text = text

    def register_section(self, section: PromptSection) -> Callable[[], None]:
        return lambda: None

    def remove_section(self, section_id: str) -> bool:
        return False

    def list_sections(self) -> tuple[PromptSection, ...]:
        return (PromptSection(section_id='base', title='Base', content=self._text, priority=10, required=True),)

    def assemble(self, variables: Mapping[str, Any] | None = None) -> PromptAssembly:
        return PromptAssembly(system_prompt=self._text, sections=self.list_sections(), total_chars=len(self._text))


class _ApprovalPauseError(RuntimeError):
    pause_state = 'waiting_approval'


class _UserInputPauseError(RuntimeError):
    pause_state = 'waiting_user_input'


class _QuarantineError(RuntimeError):
    is_quarantined = True


def _make_binding(
    *,
    engine_type: str = 'harness.loop',
    engine_version: str = 'v1',
    thread_id: str = 'sess-1',
    tool_ver: str = 'auto',
    skill_ver: str = 'auto',
) -> RunBinding:
    return RunBinding(
        engine_type=engine_type,
        engine_version=engine_version,
        engine_run_id='er-1',
        engine_thread_id=thread_id,
        tool_contract_version=tool_ver,
        skill_snapshot_version=skill_ver,
    )


async def test_full_loop_hooks_persist_before_publish_and_idempotent_start(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model = _ScriptedModelService(
        [
            ModelProviderError('transient 503', status_code=503, is_transient=True),
            [
                ModelStreamChunk(delta_thinking='think '),
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='c1', name='ro_tool', arguments={'k': 'v'}),
                    finish_reason='tool_calls',
                ),
            ],
            [ModelStreamChunk(delta_text='Final answer', finish_reason='stop', usage=ModelUsage(10, 5, 15))],
        ]
    )
    tools = _FakeToolService()
    tools.register(
        ToolDefinition(name='ro_tool', description='Read only', read_only=True, idempotent=True),
        lambda args, ctx: asyncio.sleep(0, result=f"ok:{args['k']}"),
    )
    app_ctx.provide(MODEL_SERVICE, model)
    app_ctx.provide(TOOL_SERVICE, tools)
    app_ctx.provide(PROMPT_SERVICE, _FakePromptService('SYS_PROMPT'))
    await app_ctx.plugin(ModelRetryPlugin(sleep_fn=lambda _: asyncio.sleep(0)), ModelRetryConfig(max_retries=2))
    await app_ctx.plugin(BudgetCompactionPlugin())
    await app_ctx.plugin(AgentLoopPlugin())

    observed_hooks: list[str] = []
    published_events: list[TurnEvent] = []
    storage = app_ctx.get(STORAGE_SERVICE)

    app_ctx.events.on('agent/turn-starting', lambda ctx: observed_hooks.append('turn-starting'))
    app_ctx.events.on('agent/post-step', lambda ctx: observed_hooks.append('post-step'))

    async def _pre_step(payload: dict, next_fn):
        observed_hooks.append('pre-step')
        payload['system_prompt'] = 'SYS_PROMPT'
        return await next_fn(payload)

    async def _pre_send(payload: dict, next_fn):
        observed_hooks.append('pre-send')
        return await next_fn(payload)

    def _on_session_event(ev: TurnEvent) -> None:
        published_events.append(ev)

    steered_once = False

    def _on_stopping(stop_ctx: dict) -> dict[str, Any] | None:
        nonlocal steered_once
        observed_hooks.append('turn-stopping')
        if not steered_once:
            steered_once = True
            return {'follow_up_messages': [ChatMessage(role='user', content='Double check.')]}
        return None

    app_ctx.events.on('agent/pre-step', _pre_step, priority=-50)
    app_ctx.events.on('model/pre-send', _pre_send, priority=-50)
    app_ctx.events.on('session/event', _on_session_event)
    app_ctx.events.on('agent/turn-stopping', _on_stopping)

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    req = StartRunRequest(
        run_id='run-1',
        session_id='sess-1',
        owner_id='owner-1',
        messages=(ChatMessage(role='user', content='Hello'),),
        idempotency_key='idem-run-1',
        binding=_make_binding(),
    )
    started = await loop.start(req)
    assert started.binding.tool_contract_version.startswith('sha256:')
    assert started.binding.skill_snapshot_version.startswith('sha256:')

    # Idempotent duplicate start returns same run without launching another task
    dup = await loop.start(req)
    assert dup.run_id == started.run_id

    # Conflicting request payload with same idempotency_key raises
    with pytest.raises(IdempotencyConflictError):
        await loop.start(
            StartRunRequest(
                run_id='run-1',
                session_id='sess-1',
                owner_id='owner-1',
                messages=(ChatMessage(role='user', content='DIFFERENT'),),
                idempotency_key='idem-run-1',
                binding=started.binding,
            )
        )

    streamed = [item async for item in loop.stream('run-1', owner_id='owner-1')]
    assert all(isinstance(item, TurnEvent) for item in streamed)
    seqs = [ev.sequence for ev in streamed if isinstance(ev, TurnEvent)]
    assert seqs == list(range(1, len(seqs) + 1))

    final_status = await loop.get_status('run-1', owner_id='owner-1')
    assert final_status is not None
    assert final_status.status == 'completed'
    assert len(published_events) == len(seqs)

    # Verify events were persisted in SQLite and replayable
    replayed = await storage.list_events('run-1', after_sequence=0, owner_id='owner-1')
    assert len(replayed.events) == len(seqs)
    assert 'turn-starting' in observed_hooks
    assert 'pre-step' in observed_hooks
    assert 'pre-send' in observed_hooks
    assert 'post-step' in observed_hooks
    assert observed_hooks.count('turn-stopping') == 2


async def test_persist_before_publish_does_not_emit_on_storage_failure(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model = _ScriptedModelService([[ModelStreamChunk(delta_text='hi', finish_reason='stop')]])
    app_ctx.provide(MODEL_SERVICE, model)
    await app_ctx.plugin(AgentLoopPlugin())

    storage = app_ctx.get(STORAGE_SERVICE)
    emitted: list[TurnEvent] = []
    app_ctx.events.on('session/event', emitted.append)

    orig_append = storage.append_event

    async def failing_append(*args: Any, **kwargs: Any) -> TurnEvent:
        raise RuntimeError('db write failed')

    storage.append_event = failing_append  # type: ignore[method-assign]

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    await loop.start(
        StartRunRequest(
            run_id='run-fail-persist',
            session_id='sess-fp',
            owner_id='u1',
            messages=(ChatMessage(role='user', content='hi'),),
            idempotency_key='idem-fp',
            binding=_make_binding(thread_id='sess-fp'),
        )
    )
    await asyncio.sleep(0.05)
    assert emitted == []
    storage.append_event = orig_append  # type: ignore[method-assign]


async def test_concurrent_readonly_vs_sequential_mutating_tools(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model = _ScriptedModelService(
        [
            [
                ModelStreamChunk(tool_call=ToolCallBlock(call_id='r1', name='ro', arguments={'n': 1})),
                ModelStreamChunk(tool_call=ToolCallBlock(call_id='r2', name='ro', arguments={'n': 2})),
                ModelStreamChunk(tool_call=ToolCallBlock(call_id='w1', name='rw', arguments={'n': 3})),
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='w2', name='rw', arguments={'n': 4}),
                    finish_reason='tool_calls',
                ),
            ],
            [ModelStreamChunk(delta_text='all done', finish_reason='stop')],
        ]
    )
    tools = _FakeToolService()
    active_ro = 0
    max_ro = 0
    active_rw = 0
    max_rw = 0

    async def ro_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        nonlocal active_ro, max_ro
        active_ro += 1
        max_ro = max(max_ro, active_ro)
        await asyncio.sleep(0.03)
        active_ro -= 1
        return f"ro:{args['n']}"

    async def rw_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        nonlocal active_rw, max_rw
        active_rw += 1
        max_rw = max(max_rw, active_rw)
        await asyncio.sleep(0.01)
        active_rw -= 1
        return f"rw:{args['n']}"

    tools.register(ToolDefinition(name='ro', description='ro', read_only=True), ro_handler)
    tools.register(ToolDefinition(name='rw', description='rw', read_only=False), rw_handler)

    app_ctx.provide(MODEL_SERVICE, model)
    app_ctx.provide(TOOL_SERVICE, tools)
    await app_ctx.plugin(AgentLoopPlugin())

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    await loop.start(
        StartRunRequest(
            run_id='run-conc',
            session_id='sess-conc',
            owner_id='u1',
            messages=(ChatMessage(role='user', content='go'),),
            idempotency_key='idem-conc',
            binding=_make_binding(thread_id='sess-conc'),
        )
    )
    _ = [ev async for ev in loop.stream('run-conc', owner_id='u1')]
    assert max_ro == 2
    assert max_rw == 1


async def test_pause_waiting_approval_and_waiting_user_input_and_resume(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model = _ScriptedModelService(
        [
            [ModelStreamChunk(tool_call=ToolCallBlock(call_id='ask_c', name='ask_user', arguments={'q': 'color?'}))],
            [ModelStreamChunk(tool_call=ToolCallBlock(call_id='mut_c', name='write_doc', arguments={'v': 'blue'}))],
            [ModelStreamChunk(delta_text='Saved blue.', finish_reason='stop')],
        ]
    )
    tools = _FakeToolService()

    async def ask_user_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        raise _UserInputPauseError('color?')

    async def write_doc_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        approvals = ctx.metadata.get('approvals', {})
        res = approvals.get(ctx.call_id)
        if res is None or not getattr(res, 'approved', False):
            raise _ApprovalPauseError('need approval')
        return f"wrote:{args['v']}"

    tools.register(ToolDefinition(name='ask_user', description='ask', read_only=False), ask_user_handler)
    tools.register(ToolDefinition(name='write_doc', description='write', read_only=False), write_doc_handler)

    app_ctx.provide(MODEL_SERVICE, model)
    app_ctx.provide(TOOL_SERVICE, tools)
    await app_ctx.plugin(AgentLoopPlugin())

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    await loop.start(
        StartRunRequest(
            run_id='run-pause',
            session_id='sess-pause',
            owner_id='u1',
            messages=(ChatMessage(role='user', content='update'),),
            idempotency_key='idem-pause',
            binding=_make_binding(thread_id='sess-pause'),
        )
    )
    _ = [ev async for ev in loop.stream('run-pause', owner_id='u1')]
    st1 = await loop.get_status('run-pause', owner_id='u1')
    assert st1 is not None and st1.status == 'waiting_user_input'

    await loop.resume('run-pause', owner_id='u1', resolution={'answer': 'blue'})
    _ = [ev async for ev in loop.stream('run-pause', owner_id='u1', after_sequence=st1.latest_sequence)]
    st2 = await loop.get_status('run-pause', owner_id='u1')
    assert st2 is not None and st2.status == 'waiting_approval'

    await loop.resume('run-pause', owner_id='u1', resolution={'approved': True, 'approver_id': 'u1'})
    _ = [ev async for ev in loop.stream('run-pause', owner_id='u1', after_sequence=st2.latest_sequence)]
    st3 = await loop.get_status('run-pause', owner_id='u1')
    assert st3 is not None and st3.status == 'completed'


async def test_quarantine_blocks_resume_and_cancel_preserves_quarantine(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    storage = app_ctx.get(STORAGE_SERVICE)

    model = _ScriptedModelService(
        [
            [ModelStreamChunk(tool_call=ToolCallBlock(call_id='q1', name='ext_call', arguments={'x': 1}))],
            [ModelStreamChunk(delta_text='Recovered', finish_reason='stop')],
        ]
    )
    tools = _FakeToolService()

    async def ext_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        rec = await storage.claim_tool_invocation(
            ctx.run_id, call_id=ctx.call_id, tool_name='ext_call', arguments_hash='hash1'
        )
        if rec.status == 'claimed':
            await storage.fail_tool_invocation(rec.invocation_key, error='timeout', uncertain=True)
            raise _QuarantineError('outcome unknown')
        return str(rec.result)

    tools.register(ToolDefinition(name='ext_call', description='ext', read_only=False), ext_handler)
    app_ctx.provide(MODEL_SERVICE, model)
    app_ctx.provide(TOOL_SERVICE, tools)
    await app_ctx.plugin(AgentLoopPlugin())

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    await loop.start(
        StartRunRequest(
            run_id='run-q',
            session_id='sess-q',
            owner_id='u1',
            messages=(ChatMessage(role='user', content='do external'),),
            idempotency_key='idem-q',
            binding=_make_binding(thread_id='sess-q'),
        )
    )
    _ = [ev async for ev in loop.stream('run-q', owner_id='u1')]

    st_q = await loop.get_status('run-q', owner_id='u1')
    assert st_q is not None and st_q.status == 'quarantined'

    # Cancel does NOT mask quarantined status
    st_cancel = await loop.cancel('run-q', owner_id='u1', reason='abort')
    assert st_cancel.status == 'quarantined'

    # Resume is strictly blocked while quarantined
    with pytest.raises((RunStateConflictError, QuarantinedInvocationError)):
        await loop.resume('run-q', owner_id='u1')

    # Reconcile unblocks recovery
    await storage.reconcile_tool_invocation(
        'run-q:q1',
        resolution='completed',
        result='reconciled-ok',
        reconciled_by='admin-1',
    )
    resumed = await loop.resume('run-q', owner_id='u1')
    assert resumed.status == 'running'
    _ = [ev async for ev in loop.stream('run-q', owner_id='u1', after_sequence=st_q.latest_sequence)]
    final = await loop.get_status('run-q', owner_id='u1')
    assert final is not None and final.status == 'completed'


async def test_stream_gap_detection_and_binding_mismatch_on_checkpoint(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    storage = app_ctx.get(STORAGE_SERVICE)
    app_ctx.provide(MODEL_SERVICE, _ScriptedModelService([]))
    await app_ctx.plugin(AgentLoopPlugin())

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    conv_binding = ConversationEngineBinding(engine_type='harness.loop', engine_version='v1')
    await storage.create_or_get_session('s-gap', owner_id='u1', binding=conv_binding)
    run_binding = _make_binding(thread_id='s-gap', tool_ver='t1', skill_ver='k1')
    await storage.create_or_get_run(
        'r-gap', session_id='s-gap', owner_id='u1', binding=run_binding, idempotency_key='idem-gap', request_hash='h'
    )
    await storage.append_event('r-gap', session_id='s-gap', kind='e1', payload={})
    await storage.append_event('r-gap', session_id='s-gap', kind='e2', payload={})
    await storage.append_event('r-gap', session_id='s-gap', kind='e3', payload={})
    await storage.save_checkpoint(
        Checkpoint(run_id='r-gap', session_id='s-gap', version=1, sequence=3, binding=run_binding, state={})
    )
    await storage.update_run_status('r-gap', status='completed')

    # Delete seq 2 to simulate a storage gap
    conn = await storage._ensure_conn()  # type: ignore[attr-defined]
    await conn.execute('DELETE FROM events WHERE run_id = ? AND sequence = 2', ('r-gap',))
    await conn.commit()

    items = [item async for item in loop.stream('r-gap', owner_id='u1', after_sequence=0)]
    assert len(items) == 1
    page = items[0]
    assert isinstance(page, EventPage)
    assert page.gap_detected is True
    assert page.snapshot_required is True
    assert page.snapshot is not None

    # Cross-engine checkpoint binding mismatch rejected
    with pytest.raises(BindingMismatchError):
        await storage.load_checkpoint(
            'r-gap',
            expected_binding=_make_binding(engine_type='other.engine', engine_version='v2', thread_id='s-gap'),
        )


async def test_cancel_active_run_fires_turn_aborting(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})

    class _SlowModel(_ScriptedModelService):
        async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
            yield ModelStreamChunk(delta_text='part1')
            await asyncio.sleep(5.0)
            yield ModelStreamChunk(delta_text='part2', finish_reason='stop')

    app_ctx.provide(MODEL_SERVICE, _SlowModel([]))
    await app_ctx.plugin(AgentLoopPlugin())

    aborted: list[dict[str, Any]] = []
    app_ctx.events.on('agent/turn-aborting', aborted.append)

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    await loop.start(
        StartRunRequest(
            run_id='run-cancel',
            session_id='sess-cancel',
            owner_id='u1',
            messages=(ChatMessage(role='user', content='slow'),),
            idempotency_key='idem-cancel',
            binding=_make_binding(thread_id='sess-cancel'),
        )
    )
    await asyncio.sleep(0.05)
    await loop.cancel('run-cancel', owner_id='u1', reason='user_stopped')
    _ = [ev async for ev in loop.stream('run-cancel', owner_id='u1')]

    st = await loop.get_status('run-cancel', owner_id='u1')
    assert st is not None and st.status == 'cancelled'
    assert len(aborted) == 1
    # Idempotent cancel returns cancelled without error
    st2 = await loop.cancel('run-cancel', owner_id='u1', reason='user_stopped')
    assert st2.status == 'cancelled'
