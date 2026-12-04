"""Regression tests for MCP tool_specs TTL cache and lazy MCPClient connection."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException


def test_mcp_tool_cache_ttl_isolation_deep_copy_and_invalidation():
    from weai.utils.mcp.tool_cache import MCPToolSpecCache

    now = [100.0]
    cache = MCPToolSpecCache(ttl_seconds=300.0, clock=lambda: now[0])

    specs = [{'name': 'read_doc', 'description': 'Read', 'parameters': {'type': 'object', 'properties': {}}}]
    defs = {'read_doc': {'name': 'read_doc', 'annotations': {'readOnlyHint': True}}}
    cache.set(
        'google-docs',
        'https://docsmcp.googleapis.com/mcp/v1',
        ['read_*'],
        'user-a',
        tool_specs=specs,
        tool_definitions=defs,
        instructions='Server instructions',
    )

    # Deep copy isolation: mutating returned objects must not corrupt cached data.
    hit = cache.get('google-docs', 'https://docsmcp.googleapis.com/mcp/v1', ['read_*'], 'user-a')
    assert hit is not None
    assert hit.instructions == 'Server instructions'
    hit.tool_specs[0]['description'] = 'MUTATED'
    hit.tool_definitions['read_doc']['annotations']['readOnlyHint'] = False

    hit2 = cache.get('google-docs', 'https://docsmcp.googleapis.com/mcp/v1', ['read_*'], 'user-a')
    assert hit2 is not None
    assert hit2.tool_specs[0]['description'] == 'Read'
    assert hit2.tool_definitions['read_doc']['annotations']['readOnlyHint'] is True

    # Key isolation by user_id, url, and filter_list.
    assert cache.get('google-docs', 'https://docsmcp.googleapis.com/mcp/v1', ['read_*'], 'user-b') is None
    assert cache.get('google-docs', 'https://other.example/mcp/v1', ['read_*'], 'user-a') is None
    assert cache.get('google-docs', 'https://docsmcp.googleapis.com/mcp/v1', [], 'user-a') is None

    # TTL expiration after 300s.
    now[0] = 401.0
    assert cache.get('google-docs', 'https://docsmcp.googleapis.com/mcp/v1', ['read_*'], 'user-a') is None

    # Selective invalidation.
    cache.set('srv-1', 'https://a', [], 'u1', tool_specs=specs, tool_definitions=defs, instructions=None)
    cache.set('srv-2', 'https://b', [], 'u1', tool_specs=specs, tool_definitions=defs, instructions=None)
    assert cache.invalidate(server_id='srv-1') == 1
    assert cache.get('srv-1', 'https://a', [], 'u1') is None
    assert cache.get('srv-2', 'https://b', [], 'u1') is not None
    assert cache.invalidate() == 1


@pytest.mark.asyncio
async def test_connect_mcp_server_uses_cache_and_lazy_connect_while_rechecking_auth(monkeypatch):
    from weai.utils.tools import mcp_loader as tools
    from weai.utils.mcp.client import MCPClient
    from weai.utils.mcp.tool_cache import mcp_tool_cache

    mcp_tool_cache.clear()
    connection = {
        'type': 'mcp',
        'url': 'https://mcp.example/v1',
        'auth_type': 'oauth_2.1',
        'info': {'id': 'example-mcp'},
        'config': {'enable': True},
    }
    monkeypatch.setattr(tools, 'ENABLE_TOOL_SERVERS', True)
    monkeypatch.setattr(tools.Config, 'get', AsyncMock(return_value=[connection]))
    has_access = AsyncMock(return_value=True)
    monkeypatch.setattr(tools, 'has_connection_access', has_access)
    build_headers = AsyncMock(return_value=({'Authorization': 'Bearer tok-1'}, {}))
    monkeypatch.setattr(tools, 'build_tool_server_headers', build_headers)

    connect_calls = []
    list_calls = 0

    class _FakeMCPClient(MCPClient):
        async def connect(self, url, headers=None, auth=None):
            connect_calls.append((url, headers, auth))
            await asyncio.sleep(0)
            self.client = SimpleNamespace(
                call_tool=AsyncMock(
                    return_value=SimpleNamespace(
                        model_dump=lambda **_: {'content': [{'type': 'text', 'text': 'ok'}]}
                    )
                )
            )
            self.instructions = 'Demo MCP instructions'

        async def list_tool_specs(self):
            nonlocal list_calls
            await self.ensure_connected()
            list_calls += 1
            self.tool_definitions = {'ping': {'name': 'ping', 'annotations': {'readOnlyHint': True}}}
            return [{'name': 'ping', 'description': 'Ping server', 'parameters': {'type': 'object', 'properties': {}}}]

    monkeypatch.setattr(tools, 'MCPClient', _FakeMCPClient)

    # First call: cache miss -> connects eagerly and lists tool specs once.
    client1, specs1 = await tools.connect_mcp_server(SimpleNamespace(), 'example-mcp', SimpleNamespace(id='u1'), {})
    assert len(connect_calls) == 1
    assert list_calls == 1
    assert specs1[0]['name'] == 'ping'
    assert client1.instructions == 'Demo MCP instructions'

    # Second call: cache hit -> zero connect() and zero list_tool_specs() calls; lazy connect configured.
    client2, specs2 = await tools.connect_mcp_server(SimpleNamespace(), 'example-mcp', SimpleNamespace(id='u1'), {})
    assert len(connect_calls) == 1
    assert list_calls == 1
    assert specs2 == specs1
    assert client2.instructions == 'Demo MCP instructions'
    assert client2.tool_definitions == {'ping': {'name': 'ping', 'annotations': {'readOnlyHint': True}}}
    assert client2.client is None

    # Concurrent tool calls on the lazy client trigger connect() exactly once via the lock.
    res_a, res_b = await asyncio.gather(
        client2.call_tool_raw('ping', {}),
        client2.call_tool_raw('ping', {}),
    )
    assert len(connect_calls) == 2
    assert res_a['content'][0]['text'] == 'ok'
    assert res_b['content'][0]['text'] == 'ok'

    # Disconnecting a never-connected lazy client is safe and prevents later implicit reconnects.
    client3, _ = await tools.connect_mcp_server(SimpleNamespace(), 'example-mcp', SimpleNamespace(id='u1'), {})
    assert len(connect_calls) == 2
    await client3.disconnect()
    with pytest.raises(RuntimeError, match='not connected'):
        await client3.ensure_connected()

    # Revoked connection access is enforced even when cache is warm.
    has_access.return_value = False
    assert await tools.connect_mcp_server(SimpleNamespace(), 'example-mcp', SimpleNamespace(id='u1'), {}) is None

    # Missing OAuth token still raises 401 even when cache is warm.
    has_access.return_value = True
    build_headers.return_value = ({}, {})
    with pytest.raises(HTTPException) as exc:
        await tools.connect_mcp_server(SimpleNamespace(), 'example-mcp', SimpleNamespace(id='u1'), {})
    assert exc.value.status_code == 401
    mcp_tool_cache.clear()
