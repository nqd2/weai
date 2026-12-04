import pytest


def test_explicit_read_policy_and_mutations_ignore_untrusted_annotations():
    from weai.utils.mcp.google_workspace_policy import tool_policy

    assert tool_policy('drive', 'read_file_content') == 'read'
    assert tool_policy('docs', 'read_doc') == 'read'
    assert tool_policy('sheets', 'update_values') == 'preview'
    assert tool_policy('slides', 'update_presentation') == 'preview'
    assert tool_policy('drive', 'create_file') == 'confirm'
    assert tool_policy('drive', 'request_access') == 'confirm'
    assert tool_policy('drive', 'upload_file_revision') == 'blocked'
    assert tool_policy('drive', 'read_and_delete_everything') == 'blocked'
    assert tool_policy('docs', 'search_files') == 'blocked'


def test_server_approval_receipt_binds_exact_actor_call_arguments_and_expiry(monkeypatch):
    from weai.utils.mcp.google_workspace_policy import issue_approval, valid_approval

    monkeypatch.setenv('WEAI_SECRET_KEY', 'unit-test-server-secret')
    call = {'call_id': 'c1', 'name': 'google-drive_create_file', 'arguments': '{"title":"Draft"}'}
    receipt = issue_approval('u1', 'chat', 'message', call, now=100)
    call['workspace_approval'] = receipt
    assert valid_approval('u1', 'chat', 'message', call, now=101)
    assert not valid_approval('u2', 'chat', 'message', call, now=101)
    assert not valid_approval('u1', 'other-chat', 'message', call, now=101)
    assert not valid_approval('u1', 'chat', 'message', call, now=1001)
    call['arguments'] = '{"title":"Changed"}'
    assert not valid_approval('u1', 'chat', 'message', call, now=101)


def test_staged_proposal_is_not_execution_approval():
    from weai.utils.mcp.google_workspace_policy import issue_proposal, valid_proposal, valid_approval

    call = {'call_id': 'c', 'name': 'google-drive_create_file', 'arguments': '{}',
            'workspace_target': {'url': 'https://drivemcp.googleapis.com/mcp/v1', 'generation': 1}}
    call['workspace_proposal'] = issue_proposal('u', 'chat', 'message', call)
    assert valid_proposal('u', 'chat', 'message', call)
    call['workspace_approval'] = call['workspace_proposal']
    assert not valid_approval('u', 'chat', 'message', call)
    call['workspace_target']['generation'] = 2
    assert not valid_proposal('u', 'chat', 'message', call)


@pytest.mark.asyncio
async def test_official_confirmation_cannot_be_disabled_or_model_approved(monkeypatch):
    from unittest.mock import AsyncMock
    from weai.utils.chat_runtime.tool_execution import _approval_denied, requires_mcp_tool_confirmation

    tool = {'type': 'mcp', 'google_workspace_service': 'drive', 'mcp_tool_name': 'create_file',
            'confirm_mutating_tools': False, 'annotations': {'readOnlyHint': True}}
    assert requires_mcp_tool_confirmation('create_file', tool)
    assert await _approval_denied('create_file', {'approved': True}, {},
                                  {'params': {'tool_approval_mode': 'full'}}, 'mcp', None, tool=tool)
    live_confirmation = AsyncMock(return_value=True)
    assert await _approval_denied('create_file', {'approved': True}, {},
                                  {'params': {'tool_approval_mode': 'full'}}, 'mcp', live_confirmation, tool=tool)
    live_confirmation.assert_not_called()


@pytest.mark.asyncio
async def test_official_headers_use_current_principal_and_cannot_be_overridden(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from weai.utils.tools import mcp_loader as tools
    from weai.integrations import google_workspace
    from weai.models.users import Users

    token_service = SimpleNamespace(get_access_token=AsyncMock(return_value={'access_token': 'current-user-token'}))
    monkeypatch.setattr(google_workspace, 'get_google_workspace_service', lambda: token_service)
    monkeypatch.setattr(tools, 'has_connection_access', AsyncMock(return_value=True))
    monkeypatch.setattr(Users, 'get_user_by_id', AsyncMock(return_value=SimpleNamespace(id='actor', role='user')))
    connection = {'type': 'mcp', 'url': 'https://drivemcp.googleapis.com/mcp/v1', 'auth_type': 'bearer',
                  'key': 'shared-admin-key', 'headers': {'authorization': 'Bearer attacker'}, 'forward_cookies': True}
    headers, cookies = await tools.build_tool_server_headers(connection, SimpleNamespace(cookies={'token': 'session'}), SimpleNamespace(id='actor'))
    assert headers == {'Authorization': 'Bearer current-user-token'}
    assert cookies == {}
    token_service.get_access_token.assert_awaited_once_with('actor')
    monkeypatch.setattr(tools, 'has_connection_access', AsyncMock(return_value=False))
    with pytest.raises(Exception) as error:
        await tools.build_tool_server_headers(connection, SimpleNamespace(), SimpleNamespace(id='actor'))
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_official_static_profile_connects_with_dynamic_shared_auth(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from weai.utils.tools import mcp_loader as tools

    connection = {'type': 'mcp', 'url': 'https://drivemcp.googleapis.com/mcp/v1',
                  'auth_type': 'oauth_2.1_static', 'info': {'id': 'google-drive'}, 'config': {'enable': True}}
    monkeypatch.setattr(tools, 'ENABLE_TOOL_SERVERS', True)
    monkeypatch.setattr(tools.Config, 'get', AsyncMock(return_value=[connection]))
    monkeypatch.setattr(tools, 'has_connection_access', AsyncMock(return_value=True))
    monkeypatch.setattr(tools, 'build_tool_server_headers', AsyncMock(return_value=({'Authorization': 'Bearer shared'}, {})))
    client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), list_tool_specs=AsyncMock(return_value=[]), tool_definitions={})
    monkeypatch.setattr(tools, 'MCPClient', lambda **_: client)
    actual, specs = await tools.connect_mcp_server(SimpleNamespace(), 'google-drive', SimpleNamespace(id='actor'), {})
    assert actual is client
    assert specs == []
    assert isinstance(client.connect.call_args.kwargs['auth'], tools.OAuthTokenAuth)
    assert client.connect.call_args.kwargs['headers'] is None


@pytest.mark.asyncio
async def test_pending_workspace_target_is_frozen_before_user_approval(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from weai.utils import tool_approval
    from weai.integrations import google_workspace
    from weai.utils.mcp.google_workspace_policy import valid_proposal

    token_service = SimpleNamespace(get_access_token=AsyncMock(return_value={'connection_id': 'connection', 'generation': 3}))
    monkeypatch.setattr(google_workspace, 'get_google_workspace_service', lambda: token_service)
    monkeypatch.setattr(tool_approval.Chats, 'upsert_message_to_chat_by_id_and_message_id', AsyncMock())
    monkeypatch.setattr(tool_approval, 'get_event_emitter', AsyncMock(return_value=None))
    # Streaming marks argument generation completed before the tool executes.
    call = {'type': 'function_call', 'id': 'c', 'status': 'completed', 'name': 'shortened_custom_name', 'arguments': '{"title":"Draft"}'}
    metadata = {'user_id': 'u', 'tools': {'shortened_custom_name': {
        'google_workspace_service': 'drive', 'mcp_url': 'https://drivemcp.googleapis.com/mcp/v1'}}}
    completed = {'type': 'function_call', 'call_id': 'old', 'name': 'shortened_custom_name', 'status': 'completed', 'workspace_proposal': {'expires_at': 1}}
    old_result = {'type': 'function_call_output', 'call_id': 'old', 'status': 'completed'}
    rejected = {'type': 'function_call', 'call_id': 'denied', 'name': 'shortened_custom_name', 'status': 'rejected', 'workspace_proposal': {'expires_at': 1}}
    await tool_approval.pause_for_tool_approval('chat', 'message', [completed, old_result, rejected, call], {}, metadata)
    assert call['workspace_target'] == {'url': 'https://drivemcp.googleapis.com/mcp/v1', 'service': 'drive', 'connection_id': 'connection', 'generation': 3}
    assert valid_proposal('u', 'chat', 'message', call)
    assert 'workspace_approval' not in call


@pytest.mark.asyncio
async def test_changed_generation_is_blocked_at_outbound_auth(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from weai.utils.tools import mcp_loader as tools
    from weai.models.users import Users
    from weai.integrations import google_workspace
    from weai.utils.mcp.client import MCPToolExecutionError

    token_service = SimpleNamespace(get_access_token=AsyncMock(return_value={
        'access_token': 'reconnected', 'connection_id': 'connection', 'generation': 4}))
    monkeypatch.setattr(google_workspace, 'get_google_workspace_service', lambda: token_service)
    monkeypatch.setattr(Users, 'get_user_by_id', AsyncMock(return_value=SimpleNamespace(id='u', role='user')))
    monkeypatch.setattr(tools, 'has_connection_access', AsyncMock(return_value=True))
    url = 'https://drivemcp.googleapis.com/mcp/v1'
    with pytest.raises(MCPToolExecutionError):
        await tools.build_tool_server_headers({'type': 'mcp', 'url': url}, SimpleNamespace(), SimpleNamespace(id='u'),
            metadata={'google_workspace_target': {'url': url, 'connection_id': 'connection', 'generation': 3}})
