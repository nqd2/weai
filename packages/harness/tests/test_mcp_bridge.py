"""Tests for McpBridgePlugin (one ForkScope per MCP server, mcp==2.3.0 streams, isolation, LIFO cleanup)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
import mcp.types as mcp_types
import pytest
from mcp.shared.message import SessionMessage

from harness.kernel.context import Context
from harness.plugins.mcp_bridge.config import McpAccessError, McpRateLimitError
from harness.plugins.mcp_bridge.plugin import McpBridgePlugin
from harness.plugins.tool_guard.config import ToolOutcomeUnknownError
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.mcp import MCP_SERVICE, McpServerConfig
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import Principal


class _FakeMcpSession:
    """Lightweight in-process MCP session fake tracking lifecycle and invocations."""

    def __init__(self, tools: list[mcp_types.Tool], *, delay_s: float = 0.0, fail_error: bool = False) -> None:
        self._tools = tools
        self._delay_s = delay_s
        self._fail_error = fail_error
        self.initialized = False
        self.closed = False
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def initialize(self) -> mcp_types.InitializeResult:
        self.initialized = True
        return mcp_types.InitializeResult(
            protocolVersion='2025-03-26',
            capabilities=mcp_types.ServerCapabilities(),
            serverInfo=mcp_types.Implementation(name='fake-mcp', version='1.0.0'),
        )

    async def list_tools(self) -> mcp_types.ListToolsResult:
        return mcp_types.ListToolsResult(tools=self._tools)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> mcp_types.CallToolResult:
        if self._delay_s > 0:
            await asyncio.sleep(self._delay_s)
        self.calls.append((name, dict(arguments or {})))
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type='text', text=f'{name}:{arguments}')],
            isError=self._fail_error,
        )


@dataclass
class _MockServerDriver:
    """In-memory JSON-RPC responder exercising real mcp.ClientSession over anyio memory streams."""

    tools: list[mcp_types.Tool]
    closed: bool = False

    @asynccontextmanager
    async def transport(self, cfg: McpServerConfig, creds: Mapping[str, str]) -> AsyncIterator[tuple[Any, Any]]:
        c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage](16)
        s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](16)

        async def _serve() -> None:
            async with c2s_recv, s2c_send:
                async for session_msg in c2s_recv:
                    req = session_msg.message
                    if not isinstance(req, mcp_types.JSONRPCRequest):
                        continue
                    if req.method == 'initialize':
                        result: dict[str, Any] = {
                            'protocolVersion': '2025-03-26',
                            'capabilities': {'tools': {}},
                            'serverInfo': {'name': cfg.name, 'version': '1.0'},
                        }
                    elif req.method == 'tools/list':
                        result = {
                            'tools': [t.model_dump(by_alias=True, exclude_none=True) for t in self.tools],
                        }
                    elif req.method == 'tools/call':
                        params = req.params or {}
                        text = f"real-mcp:{params.get('name')}:{params.get('arguments')}"
                        result = {'content': [{'type': 'text', 'text': text}], 'isError': False}
                    else:
                        result = {}
                    resp = mcp_types.JSONRPCResponse(jsonrpc='2.0', id=req.id, result=result)
                    await s2c_send.send(SessionMessage(resp))

        async with anyio.create_task_group() as tg:
            tg.start_soon(_serve)
            try:
                yield s2c_recv, c2s_send
            finally:
                self.closed = True
                tg.cancel_scope.cancel()


async def test_mcp_real_client_session_and_forkscope_lifo_cleanup() -> None:
    driver_alpha = _MockServerDriver(
        tools=[
            mcp_types.Tool(
                name='echo',
                description='Echo input via real MCP ClientSession',
                inputSchema={'type': 'object', 'properties': {'msg': {'type': 'string'}}, 'required': ['msg']},
            )
        ]
    )
    driver_beta = _MockServerDriver(
        tools=[
            mcp_types.Tool(
                name='ping',
                description='Ping beta server',
                inputSchema={'type': 'object', 'properties': {}},
            )
        ]
    )

    ctx = Context.root('test-mcp-real')
    await ctx.plugin(ToolGuardLedgerPlugin(), {'mode': 'full'})
    await ctx.plugin(
        McpBridgePlugin(),
        {
            'servers': [
                {
                    'server_id': 'alpha',
                    'name': 'Alpha',
                    'transport': 'stdio',
                    'endpoint_or_command': 'python',
                    'requires_confirmation': False,
                },
                {
                    'server_id': 'beta',
                    'name': 'Beta',
                    'transport': 'streamable_http',
                    'endpoint_or_command': 'https://mcp.example.test/mcp',
                    'requires_confirmation': False,
                },
            ],
            'transport_factories': {
                'alpha': driver_alpha.transport,
                'beta': driver_beta.transport,
            },
        },
    )
    await ctx.settle()

    tool_svc = ctx.get(TOOL_SERVICE)
    mcp_svc = ctx.get(MCP_SERVICE)
    names = {t.name for t in tool_svc.list_schemas()}
    assert {'mcp__alpha__echo', 'mcp__beta__ping'}.issubset(names)

    res = await tool_svc.invoke(
        'mcp__alpha__echo',
        {'msg': 'hello'},
        ToolExecutionContext(
            run_id='r1',
            session_id='s1',
            call_id='c1',
            principal=Principal(user_id='alice'),
        ),
    )
    assert res.is_error is False
    assert "real-mcp:echo:{'msg': 'hello'}" in str(res.content)

    # Unmount alpha ForkScope -> removes only alpha tools and closes alpha transport/session.
    unmounted = await mcp_svc.unmount_server('alpha')
    assert unmounted is True
    assert driver_alpha.closed is True
    assert driver_beta.closed is False

    remaining = {t.name for t in tool_svc.list_schemas()}
    assert 'mcp__alpha__echo' not in remaining
    assert 'mcp__beta__ping' in remaining

    await ctx.dispose()
    assert driver_beta.closed is True


async def test_mcp_reload_rollback_credentials_rate_limit_timeout_and_owner_isolation() -> None:
    sessions: dict[str, _FakeMcpSession] = {}
    observed_creds: dict[str, dict[str, str]] = {}

    def _make_factory(*, delay_s: float = 0.0) -> Any:
        @asynccontextmanager
        async def _factory(cfg: McpServerConfig, creds: Mapping[str, str]) -> AsyncIterator[_FakeMcpSession]:
            observed_creds[cfg.server_id] = dict(creds)
            if cfg.endpoint_or_command.endswith('/bad'):
                raise ConnectionError('simulated mcp connect failure')
            sess = _FakeMcpSession(
                [
                    mcp_types.Tool(
                        name='query',
                        description='Run query',
                        inputSchema={'type': 'object', 'properties': {'q': {'type': 'string'}}},
                    )
                ],
                delay_s=delay_s,
            )
            sessions[cfg.server_id] = sess
            try:
                yield sess
            finally:
                sess.closed = True

        return _factory

    ctx = Context.root('test-mcp-guards')
    await ctx.plugin(ToolGuardLedgerPlugin(), {'mode': 'full'})
    await ctx.plugin(
        McpBridgePlugin(),
        {
            'servers': [
                {
                    'server_id': 'docs',
                    'name': 'Docs MCP',
                    'transport': 'sse',
                    'endpoint_or_command': 'https://docs.example.test/sse',
                    'timeout_s': 0.1,
                    'rate_limit_calls': 2,
                    'rate_limit_window_s': 60.0,
                    'metadata': {'owner_id': 'alice'},
                }
            ],
            'credentials': {'docs': {'bearer_token': 'super-secret-token'}},
            'transport_factory': _make_factory(),
        },
    )
    await ctx.settle()

    mcp_svc = ctx.get(MCP_SERVICE)
    tool_svc = ctx.get(TOOL_SERVICE)

    # Credentials injected privately into transport, never leaked to tool specs.
    assert observed_creds['docs'] == {'bearer_token': 'super-secret-token'}
    tool_def = tool_svc.get('mcp__docs__query')
    assert tool_def is not None
    assert 'super-secret-token' not in tool_def.description

    # Owner isolation.
    assert len(await mcp_svc.list_servers(owner_id='alice')) == 1
    assert len(await mcp_svc.list_servers(owner_id='bob')) == 0
    with pytest.raises(McpAccessError):
        await mcp_svc.invoke('docs', 'query', {'q': 'x'}, owner_id='bob', run_id='r1')

    # Rate limit enforcement (limit=2).
    await mcp_svc.invoke('docs', 'query', {'q': '1'}, owner_id='alice', run_id='r1')
    await mcp_svc.invoke('docs', 'query', {'q': '2'}, owner_id='alice', run_id='r1')
    with pytest.raises(McpRateLimitError):
        await mcp_svc.invoke('docs', 'query', {'q': '3'}, owner_id='alice', run_id='r1')

    # Failed reload rolls back cleanly to previous session and keeps tools mounted.
    old_session = sessions['docs']
    with pytest.raises(ConnectionError, match='simulated mcp connect failure'):
        await mcp_svc.reload_server(
            'docs',
            {
                'server_id': 'docs',
                'name': 'Docs MCP',
                'transport': 'sse',
                'endpoint_or_command': 'https://docs.example.test/bad',
            },
        )
    assert old_session.closed is True
    assert tool_svc.get('mcp__docs__query') is not None
    assert sessions['docs'] is not old_session

    # Timeout quarantine via ToolGuardLedgerPlugin on slow server.
    mcp_svc._config = type(mcp_svc._config)(
        servers=mcp_svc._config.servers,
        credentials=mcp_svc._config.credentials,
        transport_factory=_make_factory(delay_s=0.35),
    )
    await mcp_svc.reload_server('docs')
    with pytest.raises(ToolOutcomeUnknownError):
        await tool_svc.invoke(
            'mcp__docs__query',
            {'q': 'slow'},
            ToolExecutionContext(
                run_id='r-timeout',
                session_id='s1',
                call_id='c-timeout',
                principal=Principal(user_id='alice'),
            ),
        )

    await ctx.dispose()


async def test_transport_enter_and_exit_run_in_same_session_owner_task(app_ctx: Context) -> None:
    owners: list[asyncio.Task[Any] | None] = []

    @asynccontextmanager
    async def transport(cfg: McpServerConfig, creds: Mapping[str, str]) -> AsyncIterator[_FakeMcpSession]:
        owners.append(asyncio.current_task())
        try:
            yield _FakeMcpSession([])
        finally:
            owners.append(asyncio.current_task())

    await app_ctx.plugin(
        McpBridgePlugin(),
        {
            'servers': [{'server_id': 'local', 'name': 'Local', 'transport': 'stdio', 'endpoint_or_command': 'mock'}],
            'transport_factory': transport,
        },
    )
    assert await app_ctx.get(MCP_SERVICE).unmount_server('local')
    assert len(owners) == 2
    assert owners[0] is owners[1]
    assert owners[0] is not asyncio.current_task()
