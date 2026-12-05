from __future__ import annotations

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from harness.seams.approval import ApprovalRequest
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import (
    ConversationEngineBinding as HarnessConversationEngineBinding,
    Principal,
    RunBinding,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.agent_runtime.agent_execution import initialize_task_state, record_tool_result
from weai.agent_runtime.contracts import HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION
from weai.agent_runtime.harness_adapter.plugins.approval_plugin import (
    WeAIApprovalConfig,
    WeAIApprovalService,
)
from weai.agent_runtime.harness_adapter.engine import WeAIHarnessEngine
from weai.agent_runtime.models import Base
from weai.agent_runtime.repository import AgentRepository
from weai.agent_runtime.tool_lifecycle import _SAFE_BUILTINS
from weai.tools import file_view_tools as builtin
from weai.utils import tool_approval
from weai.utils.tools import builtin_registry as builtin_tools_mod
from weai.utils.chat_runtime import tool_execution
from weai.utils.chat_runtime.tool_results import process_tool_result
from weai.utils.message_tree import convert_output_to_messages
from weai.utils.tool_approval import ResolveToolCallForm


async def _make_repo(tmp_path) -> tuple[Any, AgentRepository]:
    db_engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "a2ui_harness.db"}')
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return db_engine, AgentRepository(async_sessionmaker(db_engine, expire_on_commit=False))


@pytest.mark.asyncio
async def test_builtin_render_a2ui_and_process_tool_result_separation() -> None:
    result = await builtin.render_a2ui(
        surface_id='server_status',
        title='Cluster Health',
        components=[
            {
                'id': 'root',
                'component': 'Column',
                'children': [
                    {'id': 'status_badge', 'component': 'Badge', 'text': 'Degraded', 'variant': 'error'},
                    {
                        'id': 'ack_btn',
                        'component': 'Button',
                        'label': 'Acknowledge',
                        'action': {'name': 'acknowledge_alert', 'context': {'status': {'@path': '/status'}}},
                    },
                ],
            }
        ],
        data_model={'status': 'error'},
    )

    summary_text, files, embeds = await process_tool_result(
        request=None,
        tool_function_name='render_a2ui',
        tool_result=result,
        tool_type='builtin',
    )

    assert files == []
    assert len(embeds) == 1
    assert embeds[0]['type'] == 'a2ui'
    assert embeds[0]['surfaceId'] == 'server_status'
    assert embeds[0]['version'] == '1.0'

    summary = json.loads(summary_text)
    assert summary['status'] == 'rendered'
    assert summary['surface_id'] == 'server_status'
    assert summary['actions'] == ['acknowledge_alert']

    # Verify record_tool_result does NOT falsely mark step blocked due to {"status": "error"} in UI data.
    state = initialize_task_state('Show cluster status')
    step = record_tool_result(state, 'render_a2ui', summary_text)
    assert step['status'] == 'succeeded'
    assert state['status'] != 'blocked'
    assert state['steps'][-1]['status'] == 'succeeded'

    # Verify convert_output_to_messages keeps full embed payload invisible to LLM context.
    output_items = [
        {
            'type': 'function_call',
            'id': 'fc_1',
            'call_id': 'call_1',
            'name': 'render_a2ui',
            'arguments': '{"surface_id": "server_status"}',
            'status': 'completed',
        },
        {
            'type': 'function_call_output',
            'id': 'fco_1',
            'call_id': 'call_1',
            'output': [{'type': 'input_text', 'text': summary_text}],
            'embeds': embeds,
            'status': 'completed',
        },
    ]
    llm_messages = convert_output_to_messages(output_items)
    tool_msg = next(m for m in llm_messages if m.get('role') == 'tool')
    assert tool_msg['content'] == summary_text
    assert 'createSurface' not in tool_msg['content']


@pytest.mark.asyncio
async def test_builtin_render_a2ui_validation_error_and_gating(monkeypatch) -> None:
    assert 'render_a2ui' in _SAFE_BUILTINS

    bad = await builtin.render_a2ui(
        surface_id='bad',
        components=[{'id': 'root', 'component': 'ScriptTag'}],
    )
    assert bad['status'] == 'validation_error'
    assert bad['errors']

    monkeypatch.setattr(builtin_tools_mod.Config, 'get_many', AsyncMock(return_value={}))
    request = SimpleNamespace(state=SimpleNamespace(internal=False, direct=False))
    model_on = {'id': 'm1', 'info': {'meta': {'builtinTools': {'a2ui': True}}}}
    available_on = await builtin_tools_mod.get_builtin_tools(
        request, {'__user__': {'id': 'u1', 'role': 'admin'}}, model=model_on
    )
    assert 'render_a2ui' in available_on

    model_off = {'id': 'm2', 'info': {'meta': {'builtinTools': {'a2ui': False}}}}
    available_off = await builtin_tools_mod.get_builtin_tools(
        request, {'__user__': {'id': 'u1', 'role': 'admin'}}, model=model_off
    )
    assert 'render_a2ui' not in available_off


@pytest.mark.asyncio
async def test_harness_adapter_a2ui_plugin_under_allow_code_plugins_false(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    events: list[dict] = []

    async def _emit(ev: dict) -> None:
        events.append(ev)

    engine = WeAIHarnessEngine(
        repository=repo,
        transport_config={'emitter': _emit},
        provider_config={'stream_fn': AsyncMock()},
    )
    assert engine.resolved_config.allow_code_plugins is False
    try:
        async with engine:
            approval_svc = WeAIApprovalService(WeAIApprovalConfig(fail_closed=True))
            decision = await approval_svc.evaluate(
                ApprovalRequest(
                    request_id='r1:c1',
                    run_id='r1',
                    session_id='s1',
                    owner_id='u1',
                    action='render_a2ui',
                    tool_name='render_a2ui',
                    arguments={},
                )
            )
            assert decision.decision == 'allow'

            storage = engine.app.ctx.get(STORAGE_SERVICE)
            await storage.create_or_get_session(
                's-a2ui',
                owner_id='u1',
                binding=HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
            )
            await storage.create_or_get_run(
                'r-a2ui',
                session_id='s-a2ui',
                owner_id='u1',
                binding=RunBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION, 'r-a2ui', 's-a2ui', 't1', 's1'),
                idempotency_key='idem-a2ui',
                request_hash='rh-a2ui',
            )

            tools = engine.app.ctx.get(TOOL_SERVICE)
            assert tools.get('render_a2ui') is not None
            res = await tools.invoke(
                'render_a2ui',
                {
                    'surface_id': 'kpi_card',
                    'components': [{'id': 'root', 'component': 'Metric', 'label': 'Users', 'value': '42'}],
                },
                ToolExecutionContext(
                    run_id='r-a2ui',
                    session_id='s-a2ui',
                    call_id='c-a2ui',
                    principal=Principal(user_id='u1'),
                ),
            )
            assert res.is_error is False
            assert json.loads(str(res.content))['surface_id'] == 'kpi_card'

            page = await storage.list_events('r-a2ui', after_sequence=0, owner_id='u1')
            a2ui_events = [ev for ev in page.events if ev.kind == 'ui/a2ui_surface']
            assert len(a2ui_events) == 1
            assert a2ui_events[0].payload['type'] == 'a2ui'
            assert a2ui_events[0].payload['surfaceId'] == 'kpi_card'
            assert a2ui_events[0].payload['version'] == '1.0'
    finally:
        await db_engine.dispose()


def test_resolve_tool_call_form_accepts_optional_reason() -> None:
    form = ResolveToolCallForm(call_id='c1', action='reject', reason='Use read-only query instead')
    assert form.reason == 'Use read-only query instead'


@pytest.mark.asyncio
async def test_tool_approval_and_execution_rejection_reason_messages(monkeypatch) -> None:
    async def _run_reject(reason: str | None) -> str:
        message = {
            'role': 'assistant',
            'user_id': 'owner-1',
            'output': [
                {
                    'type': 'function_call',
                    'name': 'run_workspace_command',
                    'call_id': 'call-reject',
                    'status': 'pending',
                    'arguments': '{"command": "rm -rf /tmp/x"}',
                }
            ],
        }
        chat = SimpleNamespace(user_id='owner-1')
        monkeypatch.setattr(tool_approval.Chats, 'get_accessible_chat_by_id', AsyncMock(return_value=chat))

        @asynccontextmanager
        async def _edit_message_output(chat_id: str, message_id: str):
            assert (chat_id, message_id) == ('chat-1', 'assistant-1')
            yield message

        monkeypatch.setattr(tool_approval.Chats, 'edit_message_output', _edit_message_output)
        monkeypatch.setattr(tool_approval, 'get_event_emitter', AsyncMock(return_value=None))

        res = await tool_approval.resolve_tool_call_output(
            'chat-1',
            'assistant-1',
            ResolveToolCallForm(call_id='call-reject', action='reject', reason=reason),
            SimpleNamespace(id='owner-1'),
        )
        fco = next(item for item in res['output'] if item.get('type') == 'function_call_output')
        assert fco['status'] == 'rejected'
        return fco['output'][0]['text']

    assert (
        await _run_reject('  Use read-only query instead  ')
        == 'Error: tool call rejected by user. User instruction: Use read-only query instead'
    )
    assert await _run_reject(None) == 'Error: tool call rejected by user.'
    assert await _run_reject('   ') == 'Error: tool call rejected by user.'

    tool_entry = {
        'type': 'builtin',
        'direct': False,
        'callable': AsyncMock(return_value={'ok': True}),
        'spec': {'parameters': {'properties': {'query': {'type': 'string'}}}},
    }
    metadata = {
        'user_id': 'owner-1',
        'chat_id': 'temporary:session-1',
        'params': {'tool_approval_mode': 'ask'},
        'tools': {'run_query': tool_entry},
    }

    _, err_with_reason, *_ = await tool_execution.execute_tool_call(
        {'messages': []},
        metadata,
        AsyncMock(return_value={'approved': False, 'reason': '  Only inspect the first 5 rows  '}),
        {'call_id': 'c-exec-1', 'name': 'run_query', 'arguments': '{"query": "SELECT *"}'},
    )
    assert err_with_reason == 'Error: tool call rejected by user. User instruction: Only inspect the first 5 rows'

    _, err_without_reason, *_ = await tool_execution.execute_tool_call(
        {'messages': []},
        metadata,
        AsyncMock(return_value={'approved': False}),
        {'call_id': 'c-exec-2', 'name': 'run_query', 'arguments': '{"query": "SELECT *"}'},
    )
    assert err_without_reason == 'Error: tool call was not approved.'

    _, err_bool_false, *_ = await tool_execution.execute_tool_call(
        {'messages': []},
        metadata,
        AsyncMock(return_value=False),
        {'call_id': 'c-exec-3', 'name': 'run_query', 'arguments': '{"query": "SELECT *"}'},
    )
    assert err_bool_false == 'Error: tool call was not approved.'
    tool_entry['callable'].assert_not_awaited()


@pytest.mark.asyncio
async def test_third_party_mutating_mcp_tool_sets_requires_approval_in_socket_and_pause(monkeypatch) -> None:
    mutating_mcp_tool = {
        'type': 'mcp',
        'direct': False,
        'mcp_tool_name': 'delete_issue',
        'annotations': {'destructiveHint': True},
        'callable': AsyncMock(return_value={'ok': True}),
        'spec': {'parameters': {'properties': {'issue_id': {'type': 'string'}}}},
    }
    readonly_mcp_tool = {
        'type': 'mcp',
        'direct': False,
        'mcp_tool_name': 'get_issue',
        'annotations': {'readOnlyHint': True},
        'callable': AsyncMock(return_value={'ok': True}),
        'spec': {'parameters': {'properties': {'issue_id': {'type': 'string'}}}},
    }

    # 1. Socket confirmation payload in _approval_denied sets requires_approval=True for mutating third-party MCP tool.
    captured_events: list[dict] = []

    async def _event_caller(event: dict):
        captured_events.append(event)
        return False

    metadata_socket = {
        'user_id': 'owner-1',
        'chat_id': 'temporary:session-mcp',
        'params': {'tool_approval_mode': 'full'},
        'tools': {'github_delete_issue': mutating_mcp_tool},
    }
    _, err_msg, *_ = await tool_execution.execute_tool_call(
        {'messages': []},
        metadata_socket,
        _event_caller,
        {'call_id': 'c-mcp-1', 'name': 'github_delete_issue', 'arguments': '{"issue_id": "42"}'},
    )
    assert err_msg == 'Error: tool call was not approved.'
    assert len(captured_events) == 1
    assert captured_events[0]['type'] == 'confirmation'
    assert captured_events[0]['data']['tool_call']['name'] == 'github_delete_issue'
    assert captured_events[0]['data']['tool_call']['requires_approval'] is True
    mutating_mcp_tool['callable'].assert_not_awaited()

    # 2. pause_for_tool_approval marks pending/queued third-party mutating MCP calls with requires_approval=True.
    output = [
        {
            'type': 'function_call',
            'call_id': 'c-pause-1',
            'name': 'github_get_issue',
            'status': 'completed',
            'arguments': '{"issue_id": "1"}',
        },
        {
            'type': 'function_call',
            'call_id': 'c-pause-2',
            'name': 'github_delete_issue',
            'status': 'completed',
            'arguments': '{"issue_id": "42"}',
        },
    ]
    metadata_pause = {
        'user_id': 'owner-1',
        'chat_id': 'chat-mcp-1',
        'message_id': 'msg-mcp-1',
        'tools': {
            'github_get_issue': readonly_mcp_tool,
            'github_delete_issue': mutating_mcp_tool,
        },
    }
    upsert = AsyncMock()
    monkeypatch.setattr(tool_approval.Chats, 'upsert_message_to_chat_by_id_and_message_id', upsert)
    monkeypatch.setattr(tool_approval, 'get_event_emitter', AsyncMock(return_value=None))

    await tool_approval.pause_for_tool_approval('chat-mcp-1', 'msg-mcp-1', output, {}, metadata_pause)

    assert 'requires_approval' not in output[0]
    assert output[0]['status'] == 'pending'
    assert output[1]['status'] == 'queued'
    assert output[1]['requires_approval'] is True


@pytest.mark.asyncio
async def test_weai_a2ui_config_injection_enforces_catalog_extensions_and_forbidden_actions(tmp_path) -> None:
    from weai.utils.a2ui import FORBIDDEN_ACTION_NAMES, WEAI_CATALOG_ID, WEAI_EXTENSION_COMPONENTS

    db_engine, repo = await _make_repo(tmp_path)
    engine = WeAIHarnessEngine(
        repository=repo,
        provider_config={'stream_fn': AsyncMock()},
    )
    try:
        async with engine:
            storage = engine.app.ctx.get(STORAGE_SERVICE)
            await storage.create_or_get_session(
                's-a2ui-cfg',
                owner_id='u1',
                binding=HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
            )
            await storage.create_or_get_run(
                'r-a2ui-cfg',
                session_id='s-a2ui-cfg',
                owner_id='u1',
                binding=RunBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION, 'r-a2ui-cfg', 's-a2ui-cfg', 't1', 's1'),
                idempotency_key='idem-a2ui-cfg',
                request_hash='rh-a2ui-cfg',
            )
            tools = engine.app.ctx.get(TOOL_SERVICE)
            exec_ctx = ToolExecutionContext(
                run_id='r-a2ui-cfg',
                session_id='s-a2ui-cfg',
                call_id='c-a2ui-ok',
                principal=Principal(user_id='u1'),
            )

            # Extension components (Metric, Badge) and alias (Stat -> Metric) + WEAI_CATALOG_ID work via WeAIA2UIPlugin
            assert {'Metric', 'Table', 'Chart', 'Badge'} <= WEAI_EXTENSION_COMPONENTS
            res_ok = await tools.invoke(
                'render_a2ui',
                {
                    'surface_id': 'ext_surface',
                    'components': [
                        {'id': 'root', 'component': 'Column', 'children': ['stat1', 'b1']},
                        {'id': 'stat1', 'component': 'Stat', 'label': 'ARR', 'value': '$1M'},
                        {'id': 'b1', 'component': 'Badge', 'text': 'Live'},
                    ],
                },
                exec_ctx,
            )
            assert res_ok.is_error is False
            payload_ok = json.loads(str(res_ok.content))
            assert payload_ok['status'] == 'rendered'

            page = await storage.list_events('r-a2ui-cfg', owner_id='u1')
            surface_ev = next(ev for ev in page.events if ev.kind == 'ui/a2ui_surface')
            assert surface_ev.payload['messages'][0]['createSurface']['catalogId'] == WEAI_CATALOG_ID

            # Forbidden revision action names from WEAI_A2UI_CONFIG are rejected
            assert 'commit_preview' in FORBIDDEN_ACTION_NAMES
            res_bad = await tools.invoke(
                'render_a2ui',
                {
                    'surface_id': 'bad_action_surface',
                    'components': [
                        {
                            'id': 'root',
                            'component': 'Button',
                            'label': 'Approve',
                            'action': {'name': 'commit_preview'},
                        }
                    ],
                },
                ToolExecutionContext(
                    run_id='r-a2ui-cfg',
                    session_id='s-a2ui-cfg',
                    call_id='c-a2ui-bad',
                    principal=Principal(user_id='u1'),
                ),
            )
            payload_bad = json.loads(str(res_bad.content))
            assert payload_bad['status'] == 'validation_error'
            assert any('disallowed revision action' in err for err in payload_bad['errors'])

            # Builtin render_a2ui also enforces WEAI_CATALOG_ID and FORBIDDEN_ACTION_NAMES via weai.utils.a2ui
            builtin_ok = await builtin.render_a2ui(
                surface_id='builtin_ext',
                components=[{'id': 'root', 'component': 'Metric', 'label': 'MRR', 'value': '100'}],
            )
            assert builtin_ok['__weai_a2ui_embed__']['messages'][0]['createSurface']['catalogId'] == WEAI_CATALOG_ID
            builtin_bad = await builtin.render_a2ui(
                surface_id='builtin_bad',
                components=[{'id': 'root', 'component': 'Button', 'label': 'Commit', 'action': {'name': 'rollback_document'}}],
            )
            assert builtin_bad['status'] == 'validation_error'
    finally:
        await db_engine.dispose()
