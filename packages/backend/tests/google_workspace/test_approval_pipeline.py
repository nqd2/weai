from contextlib import asynccontextmanager
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_completed_streamed_call_stages_binds_approves_claims_and_executes(monkeypatch):
    from weai.integrations import google_workspace
    from weai.utils import tool_approval
    from weai.utils.chat_runtime import tool_execution
    from weai.utils.chat_runtime.tool_resumption import _claim_next_tool_call
    from weai.utils.mcp.google_workspace_policy import valid_proposal, valid_approval

    url = 'https://drivemcp.googleapis.com/mcp/v1'
    grant = {'access_token': 'synthetic', 'connection_id': 'connection', 'generation': 3}
    monkeypatch.setattr(google_workspace, 'get_google_workspace_service', lambda: SimpleNamespace(
        get_access_token=AsyncMock(return_value=grant)))
    monkeypatch.setattr(tool_approval.Config, 'get', AsyncMock(return_value=[{
        'type': 'mcp', 'url': url, 'info': {'id': 'google-drive'}, 'config': {'enable': True}}]))
    message = {'user_id': 'u', 'done': False}
    async def upsert(_chat, _message, data, **kwargs):
        message.update(data)
    monkeypatch.setattr(tool_approval.Chats, 'upsert_message_to_chat_by_id_and_message_id', upsert)
    monkeypatch.setattr(tool_approval.Chats, 'get_accessible_chat_by_id', AsyncMock(return_value=SimpleNamespace(user_id='u')))
    @asynccontextmanager
    async def edit(_chat, _message):
        yield message
    monkeypatch.setattr(tool_approval.Chats, 'edit_message_output', edit)
    monkeypatch.setattr(tool_approval, 'get_event_emitter', AsyncMock(return_value=None))
    invoke = AsyncMock(return_value={'id': 'synthetic-created-id'})
    async def provider_call(**arguments):
        return await invoke(**arguments)
    tool = {'type': 'mcp', 'google_workspace_service': 'drive', 'mcp_tool_name': 'create_file', 'mcp_url': url,
            'callable': provider_call, 'client': SimpleNamespace(workspace_invocation_lock=asyncio.Lock())}
    metadata = {'user_id': 'u', 'chat_id': 'chat', 'message_id': 'assistant',
                'params': {'tool_approval_mode': 'full'}, 'tools': {'google-drive_create_file': tool}}
    # Provider output-item completion refers to finished argument generation;
    # no function_call_output exists and no execution has taken place.
    call = {'type': 'function_call', 'id': 'call', 'call_id': 'call', 'status': 'completed',
            'name': 'google-drive_create_file', 'arguments': '{"name":"Disposable fixture","mimeType":"application/vnd.google-apps.document"}'}
    await tool_approval.pause_for_tool_approval('chat', 'assistant', [call], {}, metadata)
    assert call['status'] == 'pending'
    assert call.get('workspace_target') == {'url': url, 'service': 'drive', 'connection_id': 'connection', 'generation': 3}
    assert valid_proposal('u', 'chat', 'assistant', call)
    assert 'workspace_approval' not in call
    resolution = await tool_approval.resolve_tool_call_output('chat', 'assistant',
        tool_approval.ResolveToolCallForm(call_id='call', action='approve'), SimpleNamespace(id='u'))
    assert resolution['resume'] == 'tools'
    assert valid_approval('u', 'chat', 'assistant', call)
    claim = await _claim_next_tool_call('chat', 'assistant', metadata)
    assert claim.item is not None and not claim.waiting
    _, result, *_ = await tool_execution.execute_tool_call({}, metadata, None, claim.item)
    assert result == {'id': 'synthetic-created-id'}
    invoke.assert_awaited_once()
