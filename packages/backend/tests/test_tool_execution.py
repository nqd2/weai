import pytest


def test_tool_loop_has_a_module_logger_for_error_paths():
    import logging

    from weai.utils.chat_runtime import tool_loop

    assert isinstance(tool_loop.log, logging.Logger)


@pytest.mark.asyncio
async def test_execute_tool_call_filters_arguments_and_keeps_runtime_import():
    from weai.utils.chat_runtime import tool_loop
    from weai.utils.chat_runtime.tool_execution import execute_tool_call

    assert tool_loop.execute_tool_call is execute_tool_call

    observed = {}

    async def inspect_tool(value):
        observed['value'] = value
        return {'value': value}

    tool_call = {
        'name': 'inspect',
        'arguments': '{"value": 42, "ignored": "drop me"}',
    }
    metadata = {
        'chat_id': 'temporary-chat',
        'params': {},
        'tools': {
            'inspect': {
                'callable': inspect_tool,
                'spec': {'parameters': {'properties': {'value': {'type': 'integer'}}}},
                'type': 'builtin',
            },
        },
    }

    params, result, tool, tool_type, direct = await execute_tool_call(
        {},
        metadata,
        None,
        tool_call,
    )

    assert params == {'value': 42}
    assert observed == {'value': 42}
    assert result == {'value': 42}
    assert tool_type == 'builtin'
    assert direct is False
    assert tool['callable'] is inspect_tool
    assert tool_call['arguments'] == '{"value":42,"ignored":"drop me"}'


@pytest.mark.asyncio
async def test_independent_greeting_blocks_file_read_before_tool_execution():
    from weai.utils.chat_runtime.tool_execution import execute_tool_call

    calls = []

    async def read_file():
        calls.append('read')
        return {'content': 'private file contents'}

    metadata = {
        'chat_id': 'temporary-chat',
        'params': {},
        'resource_aware_files': True,
        'resource_greeting': True,
        'tools': {
            'view_file': {
                'callable': read_file,
                'spec': {'parameters': {'properties': {}}},
                'type': 'builtin',
            },
        },
    }

    params, result, *_ = await execute_tool_call(
        {},
        metadata,
        None,
        {'name': 'view_file', 'arguments': '{}'},
    )

    assert params == {}
    assert result['code'] == 'resource_access_not_requested'
    assert result['status'] == 'blocked'
    assert calls == []


@pytest.mark.asyncio
async def test_malformed_tool_arguments_return_a_tool_error_without_escaping():
    from weai.utils.chat_runtime.tool_execution import execute_tool_call

    params, result, tool, tool_type, direct = await execute_tool_call(
        {},
        {'tools': {'inspect': {'callable': None}}, 'chat_id': 'temporary-chat', 'params': {}},
        None,
        {'name': 'inspect', 'arguments': '{not valid json'},
    )

    assert params == {}
    assert result == 'Error: Tool arguments are not valid JSON.'
    assert tool is None
    assert tool_type is None
    assert direct is False


def test_bare_upload_uuid_routes_display_file_to_the_builtin_file_tool():
    from weai.utils.chat_runtime.tool_execution import _resolve_tool_target

    terminal = {
        'type': 'terminal',
        'direct': True,
        'server': {'is_terminal': True},
        'spec': {'parameters': {'properties': {'path': {'type': 'string'}}}},
    }
    params = {'path': '123e4567-e89b-12d3-a456-426614174000'}

    resolved_params, resolved_tool, tool_type, direct, is_file_tool = _resolve_tool_target(
        'display_file', params, terminal
    )

    assert resolved_params == params
    assert resolved_tool is terminal
    assert tool_type == 'terminal'
    assert direct is True
    assert is_file_tool is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'config_extra,expected_requires_confirm',
    [
        ({'confirm_mutating_tools': False}, False),
        ({'confirm_mutating_tools': True}, True),
        ({'confirm_mutating_tools': None}, True),
        ({}, True),
    ],
)
async def test_mcp_confirm_mutating_tools_propagates_from_config_to_confirmation_check(
    monkeypatch, config_extra, expected_requires_confirm
):
    from types import SimpleNamespace

    from weai.utils.chat_runtime.tool_execution import requires_mcp_tool_confirmation
    from weai.utils.chat_runtime.tool_resolution import _connect_mcp_tool_server
    from weai.utils.tools import mcp_loader

    connection = {
        'url': 'http://100.97.250.41:8790/mcp',
        'type': 'mcp',
        'auth_type': 'bearer',
        'key': 'secret',
        'info': {'id': 'node1_terminal', 'name': 'Node 1 Terminal'},
        'config': {'enable': True, **config_extra},
    }

    class FakeMCPClient:
        def __init__(self, event_caller=None, server_name=''):
            self.server_name = server_name
            self.instructions = None
            self.tool_definitions = {'write_file': {'annotations': {}}}

        async def connect(self, url, headers=None, auth=None):
            return None

        async def list_tool_specs(self):
            return [{'name': 'write_file', 'description': 'Write file', 'parameters': {'properties': {}}}]

        async def disconnect(self):
            return None

        async def call_tool(self, name, function_args=None):
            return {'ok': True}

    async def fake_config_get(key, default=None):
        if key == 'tool_server.connections':
            return [connection]
        return default

    async def fake_has_access(user, conn):
        return True

    async def fake_build_headers(conn, request, user, server_id='', metadata=None):
        return {'Authorization': 'Bearer secret'}, {}

    fake_cache = SimpleNamespace(
        get=lambda *args, **kwargs: None,
        set=lambda *args, **kwargs: None,
    )

    monkeypatch.setattr(mcp_loader, 'ENABLE_TOOL_SERVERS', True)
    monkeypatch.setattr(mcp_loader.Config, 'get', staticmethod(fake_config_get))
    monkeypatch.setattr(mcp_loader, 'has_connection_access', fake_has_access)
    monkeypatch.setattr(mcp_loader, 'build_tool_server_headers', fake_build_headers)
    monkeypatch.setattr(mcp_loader, 'MCPClient', FakeMCPClient)
    monkeypatch.setattr('weai.utils.mcp.tool_cache.mcp_tool_cache', fake_cache)

    adapters = SimpleNamespace(
        connect_mcp_server=mcp_loader.connect_mcp_server,
        add_or_update_system_message=lambda content, messages, append=True: messages,
        logger=SimpleNamespace(warning=lambda *a, **k: None, exception=lambda *a, **k: None),
    )
    user = SimpleNamespace(id='user-thai', role='user')
    clients = {}
    tools = {}

    await _connect_mcp_tool_server(
        request=SimpleNamespace(),
        form_data={'messages': []},
        user=user,
        extra_params={'__metadata__': {}},
        tool_id='server:mcp:node1_terminal',
        clients=clients,
        tools=tools,
        adapters=adapters,
    )

    tool_name = 'node1_terminal_write_file'
    assert tool_name in tools
    resolved_tool = tools[tool_name]
    assert resolved_tool['confirm_mutating_tools'] is expected_requires_confirm
    assert requires_mcp_tool_confirmation(tool_name, resolved_tool) is expected_requires_confirm


def test_mcp_confirm_mutating_tools_false_does_not_bypass_google_workspace_policy(monkeypatch):
    from weai.utils.chat_runtime.tool_execution import requires_mcp_tool_confirmation

    monkeypatch.setattr(
        'weai.utils.mcp.google_workspace_policy.tool_policy',
        lambda service, name: 'confirm',
    )
    tool = {
        'type': 'mcp',
        'mcp_tool_name': 'trash_file',
        'google_workspace_service': 'drive',
        'confirm_mutating_tools': False,
        'annotations': {},
    }
    assert requires_mcp_tool_confirmation('gdrive_trash_file', tool) is True
