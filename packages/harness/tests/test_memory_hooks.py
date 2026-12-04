"""Tests for MemoryPlugin owner isolation/prompt injection and HookProtocolPlugin lifecycle."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.kernel import Context
from harness.plugins.agent_loop.plugin import AgentLoopPlugin
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.hooks import HookEntryConfig, HookProtocolConfig, HookProtocolPlugin
from harness.plugins.memory import MemoryConfig, MemoryPlugin
from harness.plugins.models import count_content_tokens, deterministic_dumps
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.tool_guard.config import ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, StartRunRequest
from harness.seams.memory import MEMORY_SERVICE, MemoryQuery
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import ChatMessage, ConversationEngineBinding, Principal, RunBinding, ToolCallBlock


class _ScriptedModel(ModelService):
    def __init__(self, scripts: list[list[ModelStreamChunk]]) -> None:
        self._scripts = list(scripts)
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
        script = self._scripts.pop(0) if self._scripts else [ModelStreamChunk(delta_text='done', finish_reason='stop')]
        for chunk in script:
            await asyncio.sleep(0)
            yield chunk


def _exec_ctx(
    run_id: str = 'r1',
    session_id: str = 's1',
    user_id: str = 'alice',
    call_id: str = 'c1',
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


async def test_memory_plugin_owner_isolation_tools_and_bounded_prompt(app_ctx: Context, tmp_path: Any) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await app_ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await app_ctx.plugin(MemoryPlugin(), MemoryConfig(max_prompt_chars=260, max_prompt_entries=5))
    await _seed_run(app_ctx, run_id='r1', session_id='s1', owner_id='alice')

    tools = app_ctx.get(TOOL_SERVICE)
    memory = app_ctx.get(MEMORY_SERVICE)

    # Alice remembers two entries; Bob remembers a secret entry
    r1 = await tools.invoke(
        'remember',
        {'namespace': 'prefs', 'key': 'editor', 'content': 'Use ruff single quotes and pytest', 'tags': ['style']},
        _exec_ctx(user_id='alice', call_id='c-a1'),
    )
    assert not r1.is_error
    await tools.invoke(
        'remember',
        {'namespace': 'prefs', 'key': 'long', 'content': 'X' * 500},
        _exec_ctx(user_id='alice', call_id='c-a2'),
    )
    r_bob = await tools.invoke(
        'remember',
        {'namespace': 'prefs', 'key': 'secret', 'content': 'BOB_PRIVATE_TOKEN'},
        _exec_ctx(user_id='bob', call_id='c-b1'),
    )
    assert not r_bob.is_error

    # Alice search never sees Bob's memory
    search_res = await tools.invoke('search_memory', {}, _exec_ctx(user_id='alice', call_id='c-s1'))
    alice_search = json.loads(str(search_res.content))
    assert len(alice_search) == 2
    assert all(item['owner_id'] == 'alice' for item in alice_search)

    # Alice cannot forget Bob's memory
    bob_id = json.loads(str(r_bob.content))['memory_id']
    forget_bob_res = await tools.invoke(
        'forget', {'memory_id': bob_id}, _exec_ctx(user_id='alice', call_id='c-f1')
    )
    forget_bob = json.loads(str(forget_bob_res.content))
    assert forget_bob['deleted'] is False
    assert len(await memory.recall(MemoryQuery(owner_id='bob'))) == 1

    # Alice can forget her own memory by key
    forget_alice_res = await tools.invoke(
        'forget',
        {'namespace': 'prefs', 'key': 'long'},
        _exec_ctx(user_id='alice', call_id='c-f2'),
    )
    forget_alice = json.loads(str(forget_alice_res.content))
    assert forget_alice['deleted'] is True

    # Verify PromptService injects bounded Alice memories for Alice, and never leaks to Charlie
    model = _ScriptedModel(
        [
            [ModelStreamChunk(delta_text='ok-alice', finish_reason='stop')],
            [ModelStreamChunk(delta_text='ok-charlie', finish_reason='stop')],
        ]
    )
    app_ctx.provide(MODEL_SERVICE, model)
    await app_ctx.plugin(AgentLoopPlugin())
    loop = app_ctx.get(AGENT_LOOP_SERVICE)

    for idx, owner in enumerate(('alice', 'charlie'), start=1):
        binding = RunBinding(
            engine_type='harness.loop',
            engine_version='v1',
            engine_run_id=f'er-{idx}',
            engine_thread_id=f'sess-{idx}',
            tool_contract_version='auto',
            skill_snapshot_version='auto',
        )
        await loop.start(
            StartRunRequest(
                run_id=f'run-mem-{idx}',
                session_id=f'sess-mem-{idx}',
                owner_id=owner,
                messages=(ChatMessage(role='user', content='What editor style?'),),
                idempotency_key=f'idem-mem-{idx}',
                binding=binding,
            )
        )
        async for _ in loop.stream(f'run-mem-{idx}', owner_id=owner):
            pass

    alice_sys = next(m.content for m in model.requests[0].messages if m.role == 'system')
    charlie_sys = next(m.content for m in model.requests[1].messages if m.role == 'system')
    assert 'Use ruff single quotes and pytest' in str(alice_sys)
    assert 'BOB_PRIVATE_TOKEN' not in str(alice_sys)
    assert 'Use ruff single quotes and pytest' not in str(charlie_sys)


async def test_hooks_plugin_bridges_all_events_timeouts_fail_closed_and_correlation(
    app_ctx: Context, tmp_path: Path
) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await _seed_run(app_ctx, run_id='standalone', session_id='s-standalone', owner_id='alice')

    seen_events: list[str] = []
    hook_bus_events: list[tuple[str, dict[str, Any]]] = []
    app_ctx.events.on('hook.invoked', lambda p: hook_bus_events.append(('hook.invoked', dict(p))))
    app_ctx.events.on('hook.result', lambda p: hook_bus_events.append(('hook.result', dict(p))))

    # External command hook for PreToolUse via hooks.json (blocks path == 'forbidden.txt' via exit 2)
    hook_script = (
        'import json, sys; '
        'data = json.load(sys.stdin); '
        'path = (data.get("arguments") or {}).get("path"); '
        'sys.exit(2) if path == "forbidden.txt" else print(json.dumps({"decision": "allow"}))'
    )
    hooks_json = tmp_path / 'hooks.json'
    hooks_json.write_text(
        json.dumps(
            {
                'PreToolUse': [
                    {
                        'matcher': 'read_file',
                        'hooks': [
                            {
                                'handler_id': 'ext-cmd-pretool',
                                'command': [sys.executable, '-c', hook_script],
                                'timeout_s': 5.0,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding='utf-8',
    )

    stopped_once = False

    def _on_session_start(payload: Mapping[str, Any]) -> None:
        seen_events.append(f"SessionStart:{payload['run_id']}")

    def _on_user_prompt(_payload: Mapping[str, Any]) -> dict[str, Any]:
        seen_events.append('UserPromptSubmit')
        return {'additional_context': 'INJECTED_HOOK_CONTEXT'}

    def _on_post_tool(payload: Mapping[str, Any]) -> dict[str, Any]:
        seen_events.append(f"PostToolUse:{payload['tool_name']}")
        return {'ok': True}

    def _on_stop(_payload: Mapping[str, Any]) -> dict[str, Any] | None:
        nonlocal stopped_once
        seen_events.append('Stop')
        if not stopped_once:
            stopped_once = True
            return {'follow_up_prompt': 'Confirm completion.'}
        return None

    async def _slow_hook(_payload: Mapping[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(1.0)
        return {'decision': 'allow'}

    await app_ctx.plugin(
        HookProtocolPlugin(),
        HookProtocolConfig(
            hooks_path=hooks_json,
            fail_closed=True,
            hooks=(
                HookEntryConfig(handler_id='h-start', event='SessionStart', handler=_on_session_start),
                HookEntryConfig(handler_id='h-prompt', event='UserPromptSubmit', handler=_on_user_prompt),
                HookEntryConfig(
                    handler_id='h-timeout',
                    event='PreToolUse',
                    matcher='slow_tool',
                    handler=_slow_hook,
                    timeout_s=0.05,
                    fail_closed=True,
                ),
                HookEntryConfig(
                    handler_id='h-failopen',
                    event='PreToolUse',
                    matcher='open_tool',
                    handler=lambda _p: (_ for _ in ()).throw(RuntimeError('boom')),
                    fail_closed=False,
                ),
                HookEntryConfig(handler_id='h-post', event='PostToolUse', matcher='read_file', handler=_on_post_tool),
                HookEntryConfig(handler_id='h-stop', event='Stop', handler=_on_stop),
            ),
        ),
    )

    tools = app_ctx.get(TOOL_SERVICE)
    tools.register(
        ToolDefinition(name='read_file', description='Read', read_only=True, idempotent=True),
        lambda args, _ctx: asyncio.sleep(0, result=f"content:{args['path']}"),
    )
    tools.register(
        ToolDefinition(name='slow_tool', description='Slow', read_only=True, idempotent=True),
        lambda _a, _c: asyncio.sleep(0, result='should-not-run'),
    )
    tools.register(
        ToolDefinition(name='open_tool', description='Open', read_only=True, idempotent=True),
        lambda _a, _c: asyncio.sleep(0, result='ran-fail-open'),
    )

    # Test PreToolUse timeout fail-closed and fail-open outside loop
    slow_res = await tools.invoke('slow_tool', {}, _exec_ctx(run_id='standalone', call_id='c-slow'))
    assert slow_res.is_error
    assert 'fail-closed' in str(slow_res.content).lower()

    open_res = await tools.invoke('open_tool', {}, _exec_ctx(run_id='standalone', call_id='c-open'))
    assert not open_res.is_error
    assert open_res.content == 'ran-fail-open'

    # Run full AgentLoop testing SessionStart, UserPromptSubmit, PreToolUse deny, PreToolUse allow, PostToolUse, Stop
    model = _ScriptedModel(
        [
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='hc1', name='read_file', arguments={'path': 'forbidden.txt'})
                )
            ],
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='hc2', name='read_file', arguments={'path': 'allowed.txt'})
                )
            ],
            [ModelStreamChunk(delta_text='First stop', finish_reason='stop', usage=ModelUsage(5, 5, 10))],
            [ModelStreamChunk(delta_text='Final stop', finish_reason='stop', usage=ModelUsage(5, 5, 10))],
        ]
    )
    app_ctx.provide(MODEL_SERVICE, model)
    await app_ctx.plugin(AgentLoopPlugin())
    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    storage = app_ctx.get(STORAGE_SERVICE)

    binding = RunBinding(
        engine_type='harness.loop',
        engine_version='v1',
        engine_run_id='er-hooks',
        engine_thread_id='sess-hooks',
        tool_contract_version='auto',
        skill_snapshot_version='auto',
    )
    await loop.start(
        StartRunRequest(
            run_id='run-hooks',
            session_id='sess-hooks',
            owner_id='alice',
            messages=(ChatMessage(role='user', content='Test hooks'),),
            idempotency_key='idem-hooks',
            binding=binding,
        )
    )
    async for _ in loop.stream('run-hooks', owner_id='alice'):
        pass

    status = await loop.get_status('run-hooks', owner_id='alice')
    assert status is not None
    assert status.status == 'completed'
    assert 'SessionStart:run-hooks' in seen_events
    assert 'UserPromptSubmit' in seen_events
    assert 'PostToolUse:read_file' in seen_events
    assert seen_events.count('Stop') == 2

    # UserPromptSubmit injected additional_context into model messages
    assert any('INJECTED_HOOK_CONTEXT' in str(m.content) for m in model.requests[0].messages)

    # Durable correlated hook.invoked / hook.result events recorded in StorageService
    page = await storage.list_events('run-hooks', owner_id='alice')
    invoked = [e for e in page.events if e.kind == 'hook.invoked']
    results = [e for e in page.events if e.kind == 'hook.result']
    assert len(invoked) == len(results) >= 6
    inv_map = {e.payload['correlation_id']: e.payload for e in invoked}
    res_map = {e.payload['correlation_id']: e.payload for e in results}
    assert set(inv_map) == set(res_map)
    for cid, inv_p in inv_map.items():
        assert inv_p['handler_id'] == res_map[cid]['handler_id']

    # Confirm external PreToolUse denied forbidden.txt and allowed allowed.txt
    ext_results = [r.payload for r in results if r.payload['handler_id'] == 'ext-cmd-pretool']
    assert [r['status'] for r in ext_results] == ['denied', 'ok']
    assert any(k == 'hook.result' and p['status'] == 'timeout' for k, p in hook_bus_events)
