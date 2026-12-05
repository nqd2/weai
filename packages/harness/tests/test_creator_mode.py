"""Tests for 2-tier CreatorModePlugin and HarnessApp / build_default_registry bootstrap."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import mcp.types as mcp_types
import pytest
from pydantic import ValidationError

from harness.bootstrap import HarnessApp, build_default_registry
from harness.config.loader import resolve_4_layers
from harness.config.registry import ConfigRegistry
from harness.kernel.context import Context
from harness.kernel.service import ServiceKey
from harness.plugins.creator_mode.ast_safety import analyze_python_plugin_source
from harness.plugins.creator_mode.plugin import CreatorModePlugin
from harness.plugins.creator_mode.schemas import UnsafePluginError
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.plugins.mcp_bridge.plugin import McpBridgePlugin
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.skills.plugin import SkillsPlugin
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.approval import ApprovalRequest, ApprovalResolution
from harness.seams.mcp import MCP_SERVICE
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import Principal

_PING_SERVICE: ServiceKey[str] = ServiceKey('ping_test')


class _DeclarativeDummyPlugin:
    name: str = 'dummy-declarative'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        val = (config or {}).get('value', 'ok')
        ctx.provide(_PING_SERVICE, str(val))


async def test_tier1_introspection_and_declarative_hot_reload_on_enterprise(tmp_path: Path) -> None:
    enterprise_resolved = resolve_4_layers(profile='weai_enterprise')
    assert enterprise_resolved.allow_code_plugins is False

    registry = ConfigRegistry()
    registry.register('dummy.declarative', lambda: _DeclarativeDummyPlugin())

    ctx = Context.root('enterprise-app')
    await ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await ctx.plugin(ToolGuardLedgerPlugin(), {'mode': 'full'})
    await ctx.plugin(SkillsPlugin(), {'roots': [str(tmp_path / '.harness/skills')]})
    await ctx.plugin(McpBridgePlugin(), {})
    await ctx.plugin(
        CreatorModePlugin(),
        {
            'allow_code_plugins': True,  # Profile's allow_code_plugins=False MUST still win!
            'workspace_root': str(tmp_path),
            'resolved_config': enterprise_resolved,
            'config_registry': registry,
        },
        entry_id='creator_mode',
    )
    await ctx.settle()

    user_ctx = ctx.fork_user(Principal(user_id='alice'))
    sess_ctx = user_ctx.fork_session('sess-1', workspace=str(tmp_path))
    creator = ctx.get(CREATOR_MODE_SERVICE)

    # Enterprise lock forces Tier 2 disabled even if plugin config tried True.
    assert creator.allow_code_plugins() is False

    # Tier 1 introspection works everywhere and redacts secret config values.
    layers = creator.list_config_layers()
    assert layers['profile_name'] == 'weai_enterprise'
    assert layers['allow_code_plugins'] is False

    services = creator.inspect_services()
    service_names = {item['service'] for item in services}
    assert {'prompt', 'tools', 'skills', 'mcp', 'creator_mode'}.issubset(service_names)

    plugins = creator.list_active_plugins(owner_id='alice')
    assert any(p['entry_id'] == 'creator_mode' for p in plugins)

    # Tier 1 declarative SKILL.md hot-reload.
    tool_svc = ctx.get(TOOL_SERVICE)
    skill_res = await tool_svc.invoke(
        'apply_declarative_plugin',
        {
            'kind': 'skill',
            'spec': {
                'skill_id': 'sql-audit',
                'name': 'SQL Audit',
                'description': 'Audit SQL queries safely',
                'instructions': 'Check parameterized bindings.',
            },
        },
        ToolExecutionContext(
            run_id='r1',
            session_id='sess-1',
            call_id='c1',
            principal=Principal(user_id='alice'),
        ),
    )
    assert skill_res.is_error is False
    assert (tmp_path / '.harness/skills/sql-audit/SKILL.md').is_file()
    assert 'sql-audit' in ctx.get(PROMPT_SERVICE).assemble().system_prompt
    assert await ctx.get(SKILL_SERVICE).get_skill('sql-audit') is not None

    # Tier 1 declarative profile patch validated via Pydantic & applied to SessionContext.
    patch_res = await creator.apply_profile_patch(
        {
            'name': 'attach-ping',
            'plugins': [{'entry_id': 'ping', 'plugin': 'dummy.declarative', 'config': {'value': 'v1'}}],
            'target_scope': 'session',
        },
        target_ctx=sess_ctx,
    )
    assert patch_res['entries'] == ['ping']
    assert sess_ctx.get(_PING_SERVICE) == 'v1'

    # Hot-reload same entry_id via second patch.
    await creator.apply_profile_patch(
        {
            'name': 'update-ping',
            'plugins': [{'entry_id': 'ping', 'plugin': 'dummy.declarative', 'config': {'value': 'v2'}}],
            'target_scope': 'session',
        },
        target_ctx=sess_ctx,
    )
    assert sess_ctx.get(_PING_SERVICE) == 'v2'

    # Cannot escalate allow_code_plugins or invalid declarative schema.
    with pytest.raises(PermissionError):
        await creator.apply_profile_patch({'name': 'bad', 'allow_code_plugins': True})
    with pytest.raises(ValidationError):
        await creator.register_declarative_skill(
            {'skill_id': '../escape', 'name': 'Bad', 'description': 'x', 'instructions': 'y'}
        )

    # Tier 2 is HARD-BLOCKED on weai_enterprise (direct call AND via ToolService even in mode='full').
    with pytest.raises(PermissionError, match='allow_code_plugins=False'):
        await creator.propose_python_plugin({'name': 'evil', 'code': 'class Plugin:\n    pass\n'})
    with pytest.raises(PermissionError, match='allow_code_plugins=False'):
        await creator.load_python_plugin({'name': 'evil'})

    denied_propose = await tool_svc.invoke(
        'propose_python_plugin',
        {'name': 'evil', 'code': 'class Plugin:\n    pass\n'},
        ToolExecutionContext(
            run_id='r1',
            session_id='sess-1',
            call_id='c2',
            principal=Principal(user_id='alice'),
        ),
    )
    assert denied_propose.is_error is True
    assert 'hard-blocked' in str(denied_propose.content).lower()

    denied_load = await tool_svc.invoke(
        'load_python_plugin',
        {'name': 'evil'},
        ToolExecutionContext(
            run_id='r1',
            session_id='sess-1',
            call_id='c3',
            principal=Principal(user_id='alice'),
        ),
    )
    assert denied_load.is_error is True
    assert 'hard-blocked' in str(denied_load.content).lower()

    # Check MCP_SERVICE is also accessible and Tier 1 declarative MCP server registration works.
    @asynccontextmanager
    async def _fake_mcp_transport(cfg: Any, creds: Mapping[str, str]) -> AsyncIterator[Any]:
        class _FakeSession:
            async def initialize(self) -> None:
                return None

            async def list_tools(self) -> mcp_types.ListToolsResult:
                return mcp_types.ListToolsResult(
                    tools=[mcp_types.Tool(name='ping', description='Ping', inputSchema={'type': 'object'})]
                )

            async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> mcp_types.CallToolResult:
                return mcp_types.CallToolResult(content=[mcp_types.TextContent(type='text', text='pong')])

        yield _FakeSession()

    mcp_svc = ctx.get(MCP_SERVICE)
    mcp_svc._config = type(mcp_svc._config)(transport_factory=_fake_mcp_transport)
    mcp_res = await tool_svc.invoke(
        'apply_declarative_plugin',
        {
            'kind': 'mcp_server',
            'spec': {
                'server_id': 'decl_mcp',
                'name': 'Declarative MCP',
                'transport': 'streamable_http',
                'endpoint_or_command': 'https://decl.example.test/mcp',
            },
        },
        ToolExecutionContext(
            run_id='r1',
            session_id='sess-1',
            call_id='c4',
            principal=Principal(user_id='alice'),
        ),
    )
    assert mcp_res.is_error is False
    assert tool_svc.get('mcp__decl_mcp__ping') is not None
    assert len(await mcp_svc.list_servers(owner_id='alice')) == 1
    await ctx.dispose()


def test_tier2_ast_static_safety_checks() -> None:
    bad_import = analyze_python_plugin_source('import subprocess\nclass Plugin:\n    pass\n')
    assert bad_import.safe is False
    assert any('subprocess' in v for v in bad_import.violations)

    bad_eval = analyze_python_plugin_source('def f():\n    return eval("1+1")\n')
    assert bad_eval.safe is False
    assert any('eval' in v for v in bad_eval.violations)

    bad_dunder = analyze_python_plugin_source('def f(x):\n    return x.__globals__\n')
    assert bad_dunder.safe is False
    assert any('__globals__' in v for v in bad_dunder.violations)

    bad_syntax = analyze_python_plugin_source('def broken(:\n')
    assert bad_syntax.safe is False

    good = analyze_python_plugin_source(
        'from harness.seams.tools import TOOL_SERVICE, ToolDefinition\n'
        'class Plugin:\n'
        '    name = "safe"\n'
        '    async def apply(self, ctx, config=None):\n'
        '        pass\n'
    )
    assert good.safe is True


async def test_tier2_local_propose_approve_load_and_rollback(tmp_path: Path) -> None:
    approval_requests: list[ApprovalRequest] = []
    approve_next = True

    def _approval_handler(req: ApprovalRequest) -> ApprovalResolution:
        approval_requests.append(req)
        return ApprovalResolution(
            request_id=req.request_id,
            approved=approve_next,
            approver_id='reviewer-1' if approve_next else '',
            reason='approved' if approve_next else 'rejected',
        )

    coding_resolved = resolve_4_layers(profile='local_coding')
    assert coding_resolved.allow_code_plugins is True

    ctx = Context.root('local-coding-app')
    await ctx.plugin(
        ToolGuardLedgerPlugin(),
        {'mode': 'ask', 'approval_handler': _approval_handler},
    )
    await ctx.plugin(
        CreatorModePlugin(),
        {
            'allow_code_plugins': True,
            'workspace_root': str(tmp_path),
            'resolved_config': coding_resolved,
        },
    )
    await ctx.settle()

    creator = ctx.get(CREATOR_MODE_SERVICE)
    tool_svc = ctx.get(TOOL_SERVICE)

    # Unsafe plugin is rejected by AST check before writing.
    with pytest.raises(UnsafePluginError):
        await creator.propose_python_plugin({'name': 'bad_plug', 'code': 'import os\nos.system("id")\n'})
    assert not (tmp_path / '.harness/plugins/bad_plug/plugin.py').exists()

    # Propose valid plugin -> writes to .harness/plugins/hello_plug/plugin.py + returns unified diff.
    good_code = (
        'from harness.seams.tools import TOOL_SERVICE, ToolDefinition\n'
        '\n'
        'class Plugin:\n'
        '    name = "hello-plug"\n'
        '    inject = (TOOL_SERVICE,)\n'
        '    optional = ()\n'
        '    config_schema = None\n'
        '\n'
        '    async def apply(self, ctx, config=None):\n'
        '        tools = ctx.get(TOOL_SERVICE)\n'
        '        async def _hello(args, tctx):\n'
        '            return "hello-from-plugin"\n'
        '        disposer = tools.register(\n'
        '            ToolDefinition(name="hello_tool", description="Say hello", read_only=True, idempotent=True),\n'
        '            _hello,\n'
        '        )\n'
        '        ctx.scope.effect(disposer)\n'
    )
    proposal = await creator.propose_python_plugin({'name': 'hello_plug', 'code': good_code})
    assert proposal.mutates is True
    assert proposal.requires_approval is True
    assert '+class Plugin:' in proposal.diff
    assert proposal.path.is_file()

    # Rejected approval blocks load_python_plugin.
    approve_next = False
    with pytest.raises(PermissionError, match='Approval denied'):
        await creator.load_python_plugin({'name': 'hello_plug'})
    assert tool_svc.get('hello_tool') is None

    # Approved via ToolService invokes once and mounts into isolated ForkScope.
    approve_next = True
    load_res = await tool_svc.invoke(
        'load_python_plugin',
        {'name': 'hello_plug'},
        ToolExecutionContext(
            run_id='r1',
            session_id='s1',
            call_id='c-load',
            principal=Principal(user_id='alice'),
        ),
    )
    assert load_res.is_error is False
    assert isinstance(tool_svc.get('hello_tool'), ToolDefinition)

    # Broken reload rolls back cleanly to previous working hello_plug!
    broken_code = (
        'class Plugin:\n'
        '    name = "hello-plug"\n'
        '    async def apply(self, ctx, config=None):\n'
        '        raise RuntimeError("broken apply")\n'
    )
    await creator.propose_python_plugin({'name': 'hello_plug', 'code': broken_code})
    with pytest.raises(RuntimeError, match='broken apply'):
        await creator.load_python_plugin(
            {'name': 'hello_plug'},
            approval_resolution=ApprovalResolution(request_id='r', approved=True, approver_id='reviewer-1'),
        )
    # Previous hello_tool survived via automatic rollback!
    assert isinstance(tool_svc.get('hello_tool'), ToolDefinition)

    await ctx.dispose()


async def test_bootstrap_default_registry_and_harness_app_profiles(tmp_path: Path) -> None:
    registry = build_default_registry()
    for expected in (
        'harness.storage_sqlite',
        'harness.artifacts_local',
        'harness.execution_local',
        'harness.approval_local',
        'harness.approval_fail_closed',
        'harness.prompt_default',
        'harness.tools_default',
        'harness.agent_loop',
        'harness.plan_mode',
        'harness.subagents',
        'harness.memory',
        'harness.hooks',
        'harness.skills',
        'harness.mcp',
        'harness.creator_mode',
    ):
        assert registry.has(expected)

    coding_app = HarnessApp.from_layers(
        profile='local_coding',
        user_patch={
            'plugins': [
                {
                    'entry_id': 'storage',
                    'plugin': 'harness.storage_sqlite',
                    'config': {'db_path': str(tmp_path / 'coding.db')},
                },
                {
                    'entry_id': 'artifacts',
                    'plugin': 'harness.artifacts_local',
                    'config': {'root_dir': str(tmp_path / 'artifacts')},
                },
                {
                    'entry_id': 'execution',
                    'plugin': 'harness.execution_local',
                    'config': {'mode': 'workspace-write', 'root': str(tmp_path)},
                },
            ],
        },
        registry=registry,
    )
    async with coding_app as app:
        tool_svc = app.ctx.get(TOOL_SERVICE)
        assert tool_svc.get('read_file') is not None
        assert tool_svc.get('write_file') is not None

    readonly_app = HarnessApp.from_layers(
        profile='local_readonly',
        user_patch={
            'plugins': [
                {
                    'entry_id': 'storage',
                    'plugin': 'harness.storage_sqlite',
                    'config': {'db_path': str(tmp_path / 'readonly.db')},
                },
                {
                    'entry_id': 'artifacts',
                    'plugin': 'harness.artifacts_local',
                    'config': {'root_dir': str(tmp_path / 'artifacts')},
                },
                {
                    'entry_id': 'execution',
                    'plugin': 'harness.execution_local',
                    'config': {'mode': 'read-only', 'root': str(tmp_path)},
                },
            ],
        },
        registry=registry,
    )
    async with readonly_app as app:
        tool_svc = app.ctx.get(TOOL_SERVICE)
        denied = await tool_svc.invoke(
            'write_file',
            {'path': 'x.txt', 'content': 'nope'},
            ToolExecutionContext(
                run_id='r-ro',
                session_id='s-ro',
                call_id='c-ro',
                principal=Principal(user_id='alice'),
            ),
        )
        assert denied.is_error is True
        assert 'blocked in plan mode' in str(denied.content).lower()
