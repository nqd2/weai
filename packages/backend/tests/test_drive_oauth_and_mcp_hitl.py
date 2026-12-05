"""Regression tests for drive.file scope, Picker APIs, MCP 401 guidance, and HITL gate."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.documents import oauth as drive_oauth
from weai.documents import routes as doc_routes
from weai.utils.chat_runtime.tool_execution import (
    execute_tool_call,
    requires_mcp_tool_confirmation,
)
from weai.utils.chat_runtime.tool_resolution import (
    ToolResolutionAdapters,
    _connect_mcp_tool_server,
)


@pytest.mark.asyncio
async def test_document_oauth_delegates_to_shared_user_authority(monkeypatch):
    shared = SimpleNamespace(get_access_token=AsyncMock(return_value={'access_token': 'shared-token'}))
    monkeypatch.setattr(drive_oauth, 'get_google_workspace_service', lambda: shared)
    assert await drive_oauth.access_token_for(None, 'user-1') == 'shared-token'
    shared.get_access_token.assert_awaited_once_with('user-1')


def test_file_id_accepts_drive_urls_and_picker_file_ids():
    assert doc_routes._file_id('https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view') == '1AbCdEfGhIjKlMnOpQrStUv'
    assert doc_routes._file_id('1AbCdEfGhIjKlMnOpQrStUv') == '1AbCdEfGhIjKlMnOpQrStUv'
    with pytest.raises(HTTPException) as exc:
        doc_routes._file_id('https://example.invalid/not-drive')
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_drive_status_and_picker_token_do_not_expose_refresh_token(monkeypatch):
    import json
    from weai.models.config import Config
    user = SimpleNamespace(id='user-1', role='user')
    shared = SimpleNamespace(
        get_status=AsyncMock(return_value={'connected': True, 'scopes': ['https://www.googleapis.com/auth/drive.file']}),
        get_access_token=AsyncMock(return_value={'access_token': 'short-lived-access-token', 'expires_at': 1234,
                                                'account_email': 'user@example.test', 'refresh_token': 'never-expose'}))
    monkeypatch.setattr(doc_routes, 'get_google_workspace_service', lambda: shared)
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value='990347055283'))
    assert (await doc_routes.drive_status(user=user, db=None))['connected'] is True
    response = await doc_routes.drive_picker_token(user=user, db=None)
    payload = json.loads(response.body)
    assert payload['access_token'] == 'short-lived-access-token'
    assert 'refresh_token' not in payload
    assert response.headers['cache-control'] == 'no-store'


@pytest.mark.asyncio
async def test_import_drive_surfaces_connector_drive_error_as_http_502(monkeypatch):
    from weai.documents.drive import DriveError

    user = SimpleNamespace(id='user-1', role='user')
    monkeypatch.setattr(doc_routes, 'access_token_for', AsyncMock(return_value='short-lived-access-token'))

    class FailingGateway:
        async def call(self, route, **payload):
            raise DriveError('Connector 403: {"detail":"Connector access denied"}')

    monkeypatch.setattr(doc_routes, 'Gateway', FailingGateway)

    with pytest.raises(HTTPException) as exc:
        await doc_routes.import_drive(
            request=doc_routes.LinkRequest(url='https://drive.google.com/file/d/1AjuwwYuIvjA6MGPehXGSw1TUR-fln_F6/view'),
            user=user,
            db=SimpleNamespace(),
        )
    assert exc.value.status_code == 502
    assert 'Connector 403' in str(exc.value.detail)


@pytest.mark.asyncio
async def test_mcp_401_emits_oauth_authorization_guidance():
    events = []

    async def emitter(event):
        events.append(event)

    adapters = SimpleNamespace(
        connect_mcp_server=AsyncMock(side_effect=HTTPException(status_code=401, detail='Auth required')),
        logger=logging.getLogger('test-mcp-401'),
    )
    await _connect_mcp_tool_server(
        request=SimpleNamespace(),
        form_data={'messages': []},
        user=SimpleNamespace(id='user-1'),
        extra_params={'__event_emitter__': emitter},
        tool_id='server:mcp:google-workspace',
        clients={},
        tools={},
        adapters=adapters,
    )

    assert len(events) == 1
    assert events[0]['type'] == 'status'
    assert events[0]['data']['action'] == 'tool_oauth_required'
    assert events[0]['data']['authorization_url'] == '/oauth/clients/mcp:google-workspace/authorize'


@pytest.mark.asyncio
async def test_mcp_hitl_confirmation_gate_blocks_mutating_tools_and_allows_reads():
    calls = []

    async def mcp_read(**kwargs):
        calls.append(('read', kwargs))
        return [{'type': 'text', 'text': 'ok'}]

    async def mcp_delete(**kwargs):
        calls.append(('delete', kwargs))
        return [{'type': 'text', 'text': 'deleted'}]

    read_tool = {
        'type': 'mcp',
        'mcp_tool_name': 'search_files',
        'annotations': {'readOnlyHint': True},
        'callable': mcp_read,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }
    delete_tool = {
        'type': 'mcp',
        'mcp_tool_name': 'delete_file',
        'annotations': {'destructiveHint': True, 'readOnlyHint': False},
        'callable': mcp_delete,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }
    share_tool = {
        'type': 'mcp',
        'mcp_tool_name': 'share_file',
        'annotations': {},
        'callable': mcp_delete,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }

    assert requires_mcp_tool_confirmation('gw_search_files', read_tool) is False
    assert requires_mcp_tool_confirmation('gw_delete_file', delete_tool) is True
    assert requires_mcp_tool_confirmation('gw_share_file', share_tool) is True

    metadata = {
        'chat_id': 'temporary-chat',
        'params': {'tool_approval_mode': 'full'},
        'tools': {
            'gw_search_files': read_tool,
            'gw_delete_file': delete_tool,
        },
    }

    # Read-only MCP tool executes even without event_caller when tool_approval_mode='full'
    _, read_result, *_ = await execute_tool_call(
        {},
        metadata,
        None,
        {'name': 'gw_search_files', 'arguments': '{"query": "budget"}'},
    )
    assert read_result == [{'type': 'text', 'text': 'ok'}]

    # Mutating MCP tool fails closed without event_caller
    _, blocked_result, *_ = await execute_tool_call(
        {},
        metadata,
        None,
        {'name': 'gw_delete_file', 'arguments': '{"file_id": "file-1"}'},
    )
    assert blocked_result == 'Error: tool call was not approved.'
    assert len(calls) == 1

    # Mutating MCP tool executes only after explicit HITL confirmation
    confirmations = []

    async def approve_caller(event):
        confirmations.append(event)
        return True

    _, approved_result, *_ = await execute_tool_call(
        {},
        metadata,
        approve_caller,
        {'call_id': 'call-del-1', 'name': 'gw_delete_file', 'arguments': '{"file_id": "file-1"}'},
    )
    assert len(confirmations) == 1
    assert confirmations[0]['type'] == 'confirmation'
    assert approved_result == [{'type': 'text', 'text': 'deleted'}]


def test_build_drive_file_context_prompt_formats_and_deduplicates_picker_references():
    from weai.utils.chat_runtime.payload_pipeline import build_drive_file_context_prompt

    assert build_drive_file_context_prompt([]) is None
    assert build_drive_file_context_prompt([{'type': 'file', 'id': 'local-1', 'name': 'a.docx'}]) is None

    prompt = build_drive_file_context_prompt([
        {'type': 'file', 'id': 'local-1', 'name': 'local.docx'},
        {
            'type': 'drive_file',
            'id': '1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY',
            'drive_file_id': '1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY',
            'name': '[BK Fintech] Nhân sự 2026',
            'mime_type': 'application/vnd.google-apps.spreadsheet',
            'url': 'https://docs.google.com/spreadsheets/d/1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY/edit',
        },
        {
            'type': 'drive_file',
            'id': '1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY',
            'name': 'Duplicate should be ignored',
        },
    ])
    assert prompt is not None
    assert '[ATTACHED GOOGLE DRIVE FILES]' in prompt
    assert 'file_id=1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY' in prompt
    assert '[BK Fintech] Nhân sự 2026' in prompt
    assert 'application/vnd.google-apps.spreadsheet' in prompt
    assert 'Duplicate should be ignored' not in prompt
    assert 'local.docx' not in prompt


@pytest.mark.asyncio
async def test_chat_completion_files_handler_skips_drive_file_references():
    from weai.utils.chat_runtime.file_retrieval import chat_completion_files_handler

    events = []

    async def emitter(event):
        events.append(event)

    body = {
        'messages': [{'role': 'user', 'content': 'Summarize this sheet'}],
        'metadata': {
            'files': [
                {
                    'type': 'drive_file',
                    'id': '1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY',
                    'drive_file_id': '1p4lRFTeMT90761irTTmfWJRaHBI1tpoMZ1Yyp525ALY',
                    'name': '[BK Fintech] Nhân sự 2026',
                    'mime_type': 'application/vnd.google-apps.spreadsheet',
                }
            ]
        },
    }

    returned_body, result = await chat_completion_files_handler(
        request=None,  # type: ignore[arg-type]
        body=body,
        extra_params={'__event_emitter__': emitter},
        user=None,  # type: ignore[arg-type]
    )

    assert returned_body is body
    assert result == {'sources': []}
    assert events == []


@pytest.mark.asyncio
async def test_mcp_is_error_returns_definite_error_to_model_instead_of_outcome_unknown(monkeypatch):
    from fastapi import HTTPException
    from weai.agent_runtime.runtime import AgentRuntime
    from weai.utils.chat_runtime.tool_execution import execute_tool_call
    from weai.utils.mcp.client import MCPClient, MCPToolExecutionError

    # 1. MCPClient.normalize_tool_result raises MCPToolExecutionError on isError=True
    with pytest.raises(MCPToolExecutionError, match='File cannot be exported'):
        MCPClient.normalize_tool_result(
            {'isError': True, 'content': [{'type': 'text', 'text': 'File cannot be exported'}]}
        )

    recorded_failures = []

    class _FakeInvocation:
        retry_safe = False
        attempt_count = 1
        result_data = None

    class _FakeRuntime:
        async def begin_tool_call(self, *args, **kwargs):
            return _FakeInvocation(), True

        async def record_tool_approval(self, *args, **kwargs):
            return None

        async def fail_tool_call(self, turn_id, call_id, error, *, attempt, uncertain):
            recorded_failures.append((call_id, error, uncertain))

        async def complete_tool_call(self, *args, **kwargs):
            raise AssertionError('complete_tool_call must not run after failure')

    monkeypatch.setattr(AgentRuntime, 'configured', classmethod(lambda cls: _FakeRuntime()))

    async def mcp_explicit_error(**kwargs):
        raise MCPToolExecutionError('Google Drive API returned 403 cannotExportFile')

    async def mcp_transport_drop(**kwargs):
        raise TimeoutError('upstream MCP timed out')

    read_tool = {
        'type': 'mcp',
        'mcp_tool_name': 'read_file_content',
        'annotations': {'readOnlyHint': True},
        'callable': mcp_explicit_error,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }
    mutating_tool = {
        'type': 'mcp',
        'mcp_tool_name': 'update_file',
        'annotations': {'readOnlyHint': False},
        'callable': mcp_transport_drop,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }

    metadata = {
        'chat_id': 'saved-chat-1',
        'user_id': 'user-1',
        'agent_turn_id': 'turn-1',
        'agent_turn_attempt': 1,
        'params': {'tool_approval_mode': 'full'},
        'tools': {
            'google-drive_read_file_content': read_tool,
            'google-drive_update_file': mutating_tool,
        },
    }

    # Explicit MCP isError=True is a definite failure (uncertain=False), returning the real error to the model.
    _, result, *_ = await execute_tool_call(
        {},
        metadata,
        None,
        {
            'call_id': 'call-read-1',
            'name': 'google-drive_read_file_content',
            'arguments': '{"fileId": "file-123"}',
        },
    )
    assert result == {'error': 'Google Drive API returned 403 cannotExportFile'}
    assert recorded_failures[-1] == (
        'call-read-1',
        {
            'code': 'mcp_tool_error',
            'error_type': 'MCPToolExecutionError',
            'message': 'Google Drive API returned 403 cannotExportFile',
        },
        False,
    )

    # Unexpected transport failure on a mutating MCP tool MUST still quarantine as outcome_unknown.
    async def approve_caller(_event):
        return True

    with pytest.raises(HTTPException) as exc_info:
        await execute_tool_call(
            {},
            metadata,
            approve_caller,
            {
                'call_id': 'call-write-1',
                'name': 'google-drive_update_file',
                'arguments': '{"fileId": "file-123"}',
            },
        )
    assert exc_info.value.status_code == 502
    assert exc_info.value.detail['code'] == 'tool_outcome_unknown'
    assert recorded_failures[-1][0] == 'call-write-1'
    assert recorded_failures[-1][2] is True

    # Deterministic 4xx HTTPException (e.g. 404 Document not found) is a definite failure, not outcome_unknown.
    async def missing_doc(**kwargs):
        raise HTTPException(status_code=404, detail='Document not found')

    metadata['tools']['read_editable_document'] = {
        'type': 'builtin',
        'callable': missing_doc,
        'direct': False,
        'spec': {'parameters': {'properties': {}}},
    }
    _, not_found_result, *_ = await execute_tool_call(
        {},
        metadata,
        None,
        {
            'call_id': 'call-read-404',
            'name': 'read_editable_document',
            'arguments': '{"document_id": "missing-id"}',
        },
    )
    assert not_found_result == {'error': '404: Document not found'}
    assert recorded_failures[-1][0] == 'call-read-404'
    assert recorded_failures[-1][2] is False


@pytest.mark.asyncio
async def test_drive_picker_never_falls_back_to_independent_or_fuzzy_mcp_grants(monkeypatch):
    import json
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError
    shared = SimpleNamespace(get_access_token=AsyncMock(side_effect=GoogleWorkspaceConnectionError(
        'reconnect_required', 'Reconnect Workspace', 401)))
    monkeypatch.setattr(doc_routes, 'get_google_workspace_service', lambda: shared)
    legacy = SimpleNamespace(get_oauth_token=AsyncMock(return_value={'access_token': 'legacy-token'}))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(oauth_client_manager=legacy)))
    response = await doc_routes.drive_picker_token(request=request, user=SimpleNamespace(id='user-1'), db=None)
    assert json.loads(response.body) == {'connected': False, 'access_token': None, 'reason': 'reconnect_required'}
    legacy.get_oauth_token.assert_not_awaited()
