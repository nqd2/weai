"""Tests for SubagentsPlugin isolation, depth limits, memory stripping, background wakeup, and cancel."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest

from harness.kernel import Context
from harness.plugins.agent_loop.plugin import AgentLoopPlugin
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.memory import MemoryPlugin
from harness.plugins.models import count_content_tokens, deterministic_dumps
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.subagents.config import SubagentDepthError, SubagentsConfig
from harness.plugins.subagents.plugin import SubagentsPlugin
from harness.plugins.tool_guard.config import ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, ChildLoopOptions, StartRunRequest
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.subagents import SUBAGENT_SERVICE, SubagentSpec
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import ChatMessage, ConversationEngineBinding, Principal, RunBinding, ToolCallBlock


class _DynamicModelService(ModelService):
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.requests: list[ModelRequest] = []

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        body = deterministic_dumps(
            {
                'model': request.model,
                'messages': [{'role': m.role, 'content': str(m.content)} for m in request.messages],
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
        chunks = self._handler(request)
        if asyncio.iscoroutine(chunks):
            chunks = await chunks
        for chunk in chunks:
            await asyncio.sleep(0)
            yield chunk


def _exec_ctx(
    run_id: str = 'parent-run',
    session_id: str = 'parent-sess',
    user_id: str = 'user-1',
    call_id: str = 'call-1',
) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id=run_id,
        session_id=session_id,
        call_id=call_id,
        principal=Principal(user_id=user_id),
    )


async def _seed_run(app_ctx: Context, *, run_id: str, session_id: str, owner_id: str) -> None:
    storage = app_ctx.get(STORAGE_SERVICE)
    await storage.create_or_get_session(
        session_id,
        owner_id=owner_id,
        binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
    )
    await storage.create_or_get_run(
        run_id,
        session_id=session_id,
        owner_id=owner_id,
        binding=RunBinding(
            engine_type='harness.loop',
            engine_version='v1',
            engine_run_id=run_id,
            engine_thread_id=session_id,
            tool_contract_version='v1',
            skill_snapshot_version='v1',
        ),
        idempotency_key=f'idem:{run_id}',
        request_hash=f'hash:{run_id}',
    )


async def test_subagent_strips_mutating_memory_tools_and_enforces_depth(app_ctx: Context, tmp_path: Any) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await app_ctx.plugin(MemoryPlugin())
    await app_ctx.plugin(SubagentsPlugin(), SubagentsConfig(max_depth=2, max_concurrent=2))
    await _seed_run(app_ctx, run_id='parent-run', session_id='parent-sess', owner_id='user-1')

    seen_tool_names: list[list[str]] = []

    def _model_handler(req: ModelRequest) -> list[ModelStreamChunk]:
        tool_names = sorted(str(t['name']) for t in req.tools)
        seen_tool_names.append(tool_names)
        last = str(req.messages[-1].content)
        if last == 'try remember' and len(seen_tool_names) == 1:
            return [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='sub-c1',
                        name='remember',
                        arguments={'key': 'k', 'content': 'v'},
                    )
                )
            ]
        return [ModelStreamChunk(delta_text='child finished', finish_reason='stop', usage=ModelUsage(10, 5, 15))]

    app_ctx.provide(MODEL_SERVICE, _DynamicModelService(_model_handler))
    await app_ctx.plugin(AgentLoopPlugin())

    subagents = app_ctx.get(SUBAGENT_SERVICE)
    tools = app_ctx.get(TOOL_SERVICE)

    # Parent still has remember/forget
    parent_names = {t.name for t in tools.list_schemas()}
    assert {'remember', 'search_memory', 'forget', 'spawn_subagent', 'kill_subagent'} <= parent_names

    # Foreground spawn via tool
    res = await tools.invoke('spawn_subagent', {'task': 'try remember', 'background': False}, _exec_ctx())
    assert not res.is_error
    payload = json.loads(str(res.content))
    assert payload['status'] == 'completed'
    assert payload['output_text'] == 'child finished'
    assert payload['depth'] == 1

    # Child model request must NOT see mutating memory tools, but CAN see read-only search_memory
    assert seen_tool_names
    assert 'remember' not in seen_tool_names[0]
    assert 'forget' not in seen_tool_names[0]
    assert 'search_memory' in seen_tool_names[0]

    # Depth enforcement: max_depth=2 allows depth 1 and 2, rejects depth 3
    h_ok = await subagents.spawn(
        SubagentSpec(task='depth 2', max_depth=2),
        parent_run_id='r-d1',
        parent_session_id='s-d1',
        owner_id='user-1',
        current_depth=1,
    )
    assert h_ok.depth == 2
    await subagents.await_result(h_ok.subagent_run_id, owner_id='user-1')

    with pytest.raises(SubagentDepthError):
        await subagents.spawn(
            SubagentSpec(task='too deep', max_depth=2),
            parent_run_id='r-d2',
            parent_session_id='s-d2',
            owner_id='user-1',
            current_depth=2,
        )


async def test_subagent_background_concurrency_wakeup_and_message(app_ctx: Context, tmp_path: Any) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await app_ctx.plugin(SubagentsPlugin(), SubagentsConfig(max_depth=3, max_concurrent=2))

    active = 0
    peak_active = 0
    bg_wakeup_evt = asyncio.Event()

    async def _model_handler(req: ModelRequest) -> list[ModelStreamChunk]:
        nonlocal active, peak_active
        text = str(req.messages[-1].content)
        if text.startswith('bg-'):
            active += 1
            peak_active = max(peak_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return [ModelStreamChunk(delta_text=f'done:{text}', finish_reason='stop', usage=ModelUsage(5, 5, 10))]
        if text == 'parent-start':
            return [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='p-c1',
                        name='spawn_subagent',
                        arguments={'task': 'bg-wake', 'background': True},
                    )
                )
            ]
        if '[Background subagent wakeup notification]' in text:
            return [ModelStreamChunk(delta_text='Parent woke up!', finish_reason='stop', usage=ModelUsage(5, 5, 10))]
        if req.messages[-1].role == 'tool':
            # Wait deterministically for background subagent wakeup before parent reaches turn-stopping
            await asyncio.wait_for(bg_wakeup_evt.wait(), timeout=5.0)
            return [
                ModelStreamChunk(delta_text='Parent initial step', finish_reason='stop', usage=ModelUsage(5, 5, 10))
            ]
        return [ModelStreamChunk(delta_text=f'reply:{text}', finish_reason='stop', usage=ModelUsage(5, 5, 10))]

    app_ctx.provide(MODEL_SERVICE, _DynamicModelService(_model_handler))
    await app_ctx.plugin(AgentLoopPlugin())

    subagents = app_ctx.get(SUBAGENT_SERVICE)
    tools = app_ctx.get(TOOL_SERVICE)

    # Concurrency semaphore caps 4 concurrent spawns to peak_active <= 2
    handles = [
        await subagents.spawn(
            SubagentSpec(task=f'bg-{i}', background=True),
            parent_run_id='p-conc',
            parent_session_id='s-conc',
            owner_id='user-1',
        )
        for i in range(4)
    ]
    results = await asyncio.gather(*(subagents.await_result(h.subagent_run_id, owner_id='user-1') for h in handles))
    assert all(r.status == 'completed' for r in results)
    assert peak_active <= 2

    # Parent run spawns background subagent; turn-stopping wakes parent when subagent finishes
    wakeups: list[dict[str, Any]] = []

    def _on_wakeup(n: Mapping[str, Any]) -> None:
        note = dict(n)
        wakeups.append(note)
        if note.get('parent_run_id') == 'run-p':
            bg_wakeup_evt.set()

    app_ctx.events.on('subagent/wakeup', _on_wakeup)

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    binding = RunBinding(
        engine_type='harness.loop',
        engine_version='v1',
        engine_run_id='er-p',
        engine_thread_id='sess-p',
        tool_contract_version='auto',
        skill_snapshot_version='auto',
    )
    await loop.start(
        StartRunRequest(
            run_id='run-p',
            session_id='sess-p',
            owner_id='user-1',
            messages=(ChatMessage(role='user', content='parent-start'),),
            idempotency_key='idem-p',
            binding=binding,
        )
    )
    seen_texts: list[str] = []
    async for ev in loop.stream('run-p', owner_id='user-1'):
        if hasattr(ev, 'kind') and ev.kind == 'run/completed':
            seen_texts.append(str(ev.payload.get('text', '')))

    assert wakeups and any(w['parent_run_id'] == 'run-p' for w in wakeups)
    assert seen_texts == ['Parent woke up!']

    # Verify list_subagents & message_subagent tools
    listed = json.loads(
        str(
            (
                await tools.invoke(
                    'list_subagents',
                    {},
                    _exec_ctx(run_id='run-p', session_id='sess-p', call_id='c-list'),
                )
            ).content
        )
    )
    sub_id = next(item['subagent_run_id'] for item in listed if item['parent_run_id'] == 'run-p')
    msg_res = json.loads(
        str(
            (
                await tools.invoke(
                    'message_subagent',
                    {'subagent_run_id': sub_id, 'message': 'follow-up'},
                    _exec_ctx(run_id='run-p', session_id='sess-p', call_id='c-msg'),
                )
            ).content
        )
    )
    assert msg_res['status'] == 'completed'
    assert msg_res['output_text'] == 'reply:follow-up'


async def test_subagent_cascading_cancel_kill_and_token_budget(app_ctx: Context, tmp_path: Any) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await app_ctx.plugin(SubagentsPlugin(), SubagentsConfig(max_depth=3, max_concurrent=4, default_token_budget=50))
    await _seed_run(app_ctx, run_id='parent-kill', session_id='sess-kill', owner_id='user-1')

    async def _model_handler(req: ModelRequest) -> list[ModelStreamChunk]:
        text = str(req.messages[-1].content)
        if text == 'slow':
            await asyncio.sleep(2.0)
            return [ModelStreamChunk(delta_text='too late', finish_reason='stop')]
        if text == 'expensive':
            return [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='e1', name='noop', arguments={}),
                    usage=ModelUsage(100, 100, 200),
                )
            ]
        return [ModelStreamChunk(delta_text='ok', finish_reason='stop', usage=ModelUsage(5, 5, 10))]

    tools = app_ctx.get(TOOL_SERVICE)
    tools.register(
        ToolDefinition(name='noop', description='Noop', read_only=True, idempotent=True),
        lambda _a, _c: asyncio.sleep(0, result='ok'),
    )
    app_ctx.provide(MODEL_SERVICE, _DynamicModelService(_model_handler))
    await app_ctx.plugin(AgentLoopPlugin())

    subagents = app_ctx.get(SUBAGENT_SERVICE)

    # Token budget exceeded fails the subagent
    h_budget = await subagents.spawn(
        SubagentSpec(task='expensive', metadata={'max_tokens': 50}),
        parent_run_id='p-bud',
        parent_session_id='s-bud',
        owner_id='user-1',
    )
    res_budget = await subagents.await_result(h_budget.subagent_run_id, owner_id='user-1')
    assert res_budget.status == 'failed'
    assert 'token budget' in str(res_budget.error).lower()

    # Cascading cancellation when parent fires agent/turn-aborting
    h_slow = await subagents.spawn(
        SubagentSpec(task='slow', background=True),
        parent_run_id='parent-abort-1',
        parent_session_id='sess-abort-1',
        owner_id='user-1',
    )
    await asyncio.sleep(0.05)
    await app_ctx.events.serial(
        'agent/turn-aborting',
        {'run_id': 'parent-abort-1', 'session_id': 'sess-abort-1', 'owner_id': 'user-1', 'reason': 'user_cancel'},
    )
    res_cancelled = await subagents.await_result(h_slow.subagent_run_id, owner_id='user-1')
    assert res_cancelled.status == 'cancelled'

    # Explicit kill_subagent tool
    h_kill = await subagents.spawn(
        SubagentSpec(task='slow', background=True),
        parent_run_id='parent-kill',
        parent_session_id='sess-kill',
        owner_id='user-1',
    )
    await asyncio.sleep(0.05)
    kill_out = json.loads(
        str(
            (
                await tools.invoke(
                    'kill_subagent',
                    {'subagent_run_id': h_kill.subagent_run_id},
                    _exec_ctx(run_id='parent-kill', session_id='sess-kill', call_id='c-kill'),
                )
            ).content
        )
    )
    assert kill_out['cancelled'] is True
    res_killed = await subagents.await_result(h_kill.subagent_run_id, owner_id='user-1')
    assert res_killed.status == 'cancelled'


@pytest.mark.parametrize('cleanup', ['cancel', 'dispose'])
async def test_alternate_loop_creates_and_releases_child_scope(app_ctx: Context, cleanup: str) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model_entered = asyncio.Event()
    child_released = asyncio.Event()

    async def hold_run(_req: ModelRequest) -> list[ModelStreamChunk]:
        model_entered.set()
        await asyncio.Event().wait()
        return []

    app_ctx.provide(MODEL_SERVICE, _DynamicModelService(hold_run))
    await app_ctx.plugin(AgentLoopPlugin())
    runtime = app_ctx.get(AGENT_LOOP_SERVICE)
    children: list[tuple[Context, ChildLoopOptions]] = []

    class AlternateLoop:
        def create_child_loop(self, ctx: Context, options: ChildLoopOptions) -> AgentLoopService:
            children.append((ctx, options))
            ctx.scope.effect(child_released.set)
            return runtime.create_child_loop(ctx, options)

    app_ctx.provide(AGENT_LOOP_SERVICE, AlternateLoop())
    plugin_scope = await app_ctx.plugin(SubagentsPlugin())
    service = app_ctx.get(SUBAGENT_SERVICE)
    handle = await service.spawn(
        SubagentSpec(task='wait', model='child-model', metadata={'max_steps': 7}),
        parent_run_id='parent',
        parent_session_id='session',
        owner_id='alice',
    )

    assert len(children) == 1
    ctx, options = children[0]
    assert ctx.session_id == handle.session_id
    assert ctx.principal.user_id == 'alice'
    assert options.max_steps == 7
    assert options.model == 'child-model'
    await asyncio.wait_for(model_entered.wait(), timeout=2)
    if cleanup == 'cancel':
        assert await service.cancel(handle.subagent_run_id, owner_id='alice')
    else:
        await plugin_scope.dispose()
    assert child_released.is_set()
    assert ctx.scope.disposed


async def test_failed_child_factory_releases_partial_scope(app_ctx: Context) -> None:
    released = asyncio.Event()

    class UnavailableLoop:
        def create_child_loop(self, ctx: Context, options: ChildLoopOptions) -> AgentLoopService:
            ctx.scope.effect(released.set)
            raise RuntimeError('provider unavailable')

    app_ctx.provide(AGENT_LOOP_SERVICE, UnavailableLoop())
    await app_ctx.plugin(SubagentsPlugin())
    service = app_ctx.get(SUBAGENT_SERVICE)
    with pytest.raises(RuntimeError, match='provider unavailable'):
        await service.spawn(
            SubagentSpec(task='run'),
            parent_run_id='parent',
            parent_session_id='session',
            owner_id='alice',
        )
    assert released.is_set()


async def test_subagents_without_mounted_parent_loop_use_scoped_default(app_ctx: Context) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model = _DynamicModelService(lambda _: [ModelStreamChunk(delta_text='done', finish_reason='stop')])
    app_ctx.provide(MODEL_SERVICE, model)
    await app_ctx.plugin(SubagentsPlugin())
    service = app_ctx.get(SUBAGENT_SERVICE)
    handle = await service.spawn(
        SubagentSpec(task='run'),
        parent_run_id='parent',
        parent_session_id='session',
        owner_id='alice',
    )
    result = await service.await_result(handle.subagent_run_id, owner_id='alice')
    assert result.status == 'completed'
    assert result.output_text == 'done'
    assert app_ctx.try_get(AGENT_LOOP_SERVICE) is None
