"""Regression tests for Google Workspace CLI skills, OOXML inspector, routing, and batch approval preview."""

from __future__ import annotations

import json
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


def _build_synthetic_xlsx(target: Path) -> None:
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Progress" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    shared_strings_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2" uniqueCount="2">'
        '<si><t>Alice</t></si>'
        '<si><t>In Progress</t></si>'
        '</sst>'
    )
    sheet_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
        'Target="../comments1.xml"/>'
        '</Relationships>'
    )
    comments_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<commentList><comment ref="C3"><text><r><t>Min Case hours</t></r></text></comment></commentList>'
        '</comments>'
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="4">'
        '<c r="B4" t="s"><v>0</v></c>'
        '<c r="C4"><v>6</v></c>'
        '<c r="D4"><f t="shared" ref="D4:D5" si="1">SUMIF(K:M,B4,M:M)</f><v>4.5</v></c>'
        '<c r="N4" t="s"><v>1</v></c>'
        '</row>'
        '<row r="5">'
        '<c r="D5"><f t="shared" si="1"/><v>0</v></c>'
        '</row>'
        '</sheetData>'
        '<mergeCells count="1"><mergeCell ref="C33:I36"/></mergeCells>'
        '<dataValidations count="1">'
        '<dataValidation type="list" sqref="N4:N20">'
        '<formula1>"Not Started,In Progress,Done"</formula1>'
        '</dataValidation>'
        '</dataValidations>'
        '</worksheet>'
    )
    with zipfile.ZipFile(target, 'w') as archive:
        archive.writestr('xl/workbook.xml', workbook_xml)
        archive.writestr('xl/_rels/workbook.xml.rels', wb_rels_xml)
        archive.writestr('xl/sharedStrings.xml', shared_strings_xml)
        archive.writestr('xl/worksheets/_rels/sheet1.xml.rels', sheet_rels_xml)
        archive.writestr('xl/comments1.xml', comments_xml)
        archive.writestr('xl/worksheets/sheet1.xml', sheet_xml)


def test_inspect_xlsx_extracts_comments_merges_validations_and_shared_formulas(tmp_path: Path):
    from weai.agent_runtime.skills.google_workspace.gsheets.scripts.inspect_xlsx import inspect_workbook

    xlsx = tmp_path / 'sample.xlsx'
    _build_synthetic_xlsx(xlsx)

    report = inspect_workbook(xlsx, sheet_names={'Progress'})
    assert report['all_sheets'] == ['Progress']
    assert len(report['inspected_sheets']) == 1
    sheet = report['inspected_sheets'][0]
    assert sheet['comments'] == {'C3': 'Min Case hours'}
    assert sheet['merged_cells'] == ['C33:I36']
    assert sheet['data_validations'][0]['sqref'] == 'N4:N20'
    assert 'In Progress' in (sheet['data_validations'][0]['formula1'] or '')
    assert len(sheet['formulas']) == 2
    assert 'SUMIF(K:M,B4,M:M)' in sheet['formulas'][0]['formula']
    assert 'shared_ref:1' in sheet['formulas'][1]['formula']
    assert sheet['rows'][0]['cells']['B4'] == 'Alice'


@pytest.mark.asyncio
async def test_read_google_workspace_skill_serves_all_five_services_and_blocks_traversal():
    from weai.agent_runtime.google_workspace_cli_tools import read_google_workspace_skill
    from weai.integrations.google_workspace import CLI_SERVICE_NAMES

    user = {'id': 'u-1', 'role': 'user'}
    for service in CLI_SERVICE_NAMES:
        result = await read_google_workspace_skill(service, __user__=user)
        assert 'error' not in result
        assert service in result['text']

    gsheets_res = await read_google_workspace_skill('gsheets', __user__=user)
    assert 'inspect_xlsx.py' in gsheets_res['text']

    blocked = await read_google_workspace_skill('gsheets', path='../gdrive/SKILL.md', __user__=user)
    assert blocked == {'error': 'Only skill Markdown files may be read'}


@pytest.mark.asyncio
async def test_active_scope_profile_defaults_to_full_when_cli_enabled(monkeypatch):
    from weai.integrations.google_workspace.registry import SCOPE_PROFILE_FULL, active_scope_profile
    from weai.models.config import Config

    monkeypatch.delenv('GOOGLE_WORKSPACE_SCOPE_PROFILE', raising=False)

    async def fake_get(key, default=None, db=None):
        values = {
            'google_workspace.cli.scope_profile': None,
            'google_workspace.cli.enable': True,
        }
        return values.get(key, default)

    monkeypatch.setattr(Config, 'get', staticmethod(fake_get))
    assert await active_scope_profile() == SCOPE_PROFILE_FULL


def test_detect_google_workspace_cli_ids_from_files_and_urls():
    from weai.integrations.google_workspace import detect_google_workspace_cli_ids

    detected_files = detect_google_workspace_cli_ids(
        files=[{'type': 'drive_file', 'mime_type': 'application/vnd.google-apps.spreadsheet'}],
        messages=[{'role': 'user', 'content': 'Check this sheet'}],
    )
    assert detected_files == ['server:gworkspace:gsheets', 'server:gworkspace:gdrive']

    detected_urls = detect_google_workspace_cli_ids(
        files=[],
        messages=[
            {
                'role': 'user',
                'content': 'Compare https://docs.google.com/spreadsheets/d/abc123/edit and https://docs.google.com/document/d/doc1/edit',
            }
        ],
    )
    assert detected_urls == [
        'server:gworkspace:gsheets',
        'server:gworkspace:gdrive',
        'server:gworkspace:gdocs',
    ]


def _make_fake_adapters(
    *,
    config_map: dict,
    connected_mcp: list[str],
    system_messages: list[str],
):
    from weai.utils.chat_runtime.tool_resolution import ToolResolutionAdapters

    async def fake_config_get(key, default=None):
        return config_map.get(key, default)

    async def fake_connect_mcp(_req, server_id, _user, _extra):
        connected_mcp.append(server_id)
        return None

    def fake_add_sys(msg, messages, append=True):
        system_messages.append(msg)
        return [*messages, {'role': 'system', 'content': msg}]

    noop_log = SimpleNamespace(
        debug=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        exception=lambda *a, **k: None,
    )
    return ToolResolutionAdapters(
        config_get=fake_config_get,
        connect_mcp_server=fake_connect_mcp,
        get_tools=None,
        get_terminal_tools=None,
        get_terminal_agents_md=None,
        add_terminal_agents_md=None,
        add_or_update_system_message=fake_add_sys,
        get_builtin_tool_spec=None,
        display_file=None,
        get_builtin_tools=None,
        get_attached_knowledge=None,
        filter_user_terminal_tools=None,
        apply_tool_search=None,
        legacy_tool_calling_handler=None,
        logger=noop_log,
    )


@pytest.mark.asyncio
async def test_tool_resolution_auto_activates_gworkspace_cli_and_skips_legacy_mcp(monkeypatch):
    import weai.agent_runtime.google_workspace_cli_tools as cli_tools
    import weai.integrations.google_workspace as gw_pkg
    import weai.models.groups as groups_mod
    from weai.utils.chat_runtime.tool_resolution import _resolve_selected_tools

    connected_mcp: list[str] = []
    system_messages: list[str] = []
    config_map = {
        'google_workspace.cli.enable': True,
        'tool_server.connections': [
            {
                'type': 'mcp',
                'url': 'https://drivemcp.googleapis.com/mcp/v1',
                'info': {'id': 'google-drive'},
                'config': {'enable': True},
            },
            {
                'type': 'mcp',
                'url': 'https://sheetsmcp.googleapis.com/mcp/v1',
                'info': {'id': 'google-sheets'},
                'config': {'enable': True},
            },
        ],
    }

    async def fake_groups(_uid, include_inherited=True):
        return []

    async def fake_configured_cli(cli, *, db=None):
        return {'type': 'gworkspace', 'cli': cli, 'config': {'enable': True, 'access_grants': []}}

    async def fake_has_access(_user, _conn, user_group_ids=None):
        return True

    class _FakeGwService:
        async def get_status(self, _uid):
            return {'cli_services': {'gdrive': True, 'gsheets': True}}

    async def fake_build_cli_tools(cli, _extra):
        return {
            f'{cli}_readonly': {'spec': {'name': f'{cli}_readonly'}, 'type': 'gworkspace'},
            f'{cli}_mutate': {'spec': {'name': f'{cli}_mutate'}, 'type': 'gworkspace'},
        }

    async def fake_build_skill_tool(_extra):
        return {'read_google_workspace_skill': {'spec': {'name': 'read_google_workspace_skill'}, 'type': 'builtin'}}

    async def fake_inject_workspace(tools, _extra):
        tools['write_workspace_file'] = {'spec': {'name': 'write_workspace_file'}, 'type': 'builtin'}
        tools['run_workspace_command'] = {'spec': {'name': 'run_workspace_command'}, 'type': 'builtin'}

    monkeypatch.setattr(groups_mod.Groups, 'get_groups_by_member_id', staticmethod(fake_groups))
    monkeypatch.setattr(gw_pkg, 'configured_cli_service', fake_configured_cli)
    monkeypatch.setattr(gw_pkg, 'get_google_workspace_service', lambda: _FakeGwService())
    monkeypatch.setitem(
        sys.modules,
        'weai.utils.access_control',
        types.SimpleNamespace(has_connection_access=fake_has_access),
    )
    monkeypatch.setattr(cli_tools, 'build_google_workspace_cli_tools', fake_build_cli_tools)
    monkeypatch.setattr(cli_tools, 'build_google_workspace_skill_tool', fake_build_skill_tool)
    monkeypatch.setattr(
        'weai.utils.chat_runtime.tool_resolution._inject_workspace_tools_for_cli',
        fake_inject_workspace,
    )

    adapters = _make_fake_adapters(
        config_map=config_map,
        connected_mcp=connected_mcp,
        system_messages=system_messages,
    )
    form_data = {'messages': [{'role': 'user', 'content': 'Read this sheet'}]}
    metadata = {
        'tool_ids': ['server:mcp:google-drive', 'server:mcp:google-sheets'],
        'files': [{'type': 'drive_file', 'mime_type': 'application/vnd.google-apps.spreadsheet'}],
    }
    user = SimpleNamespace(id='u-1', role='user')

    tools_dict, _ = await _resolve_selected_tools(None, form_data, user, metadata, {}, {}, None, adapters)

    assert connected_mcp == []
    assert {'gsheets_readonly', 'gsheets_mutate', 'gdrive_readonly', 'gdrive_mutate'}.issubset(tools_dict)
    assert {'read_google_workspace_skill', 'write_workspace_file', 'run_workspace_command'}.issubset(tools_dict)
    assert any('inspect_xlsx.py' in msg and 'work/batch.json' in msg for msg in system_messages)


@pytest.mark.asyncio
async def test_pause_for_tool_approval_attaches_batch_preview_without_breaking_proposal(monkeypatch):
    import weai.agent_runtime.sandbox as sandbox_mod
    import weai.integrations.google_workspace as gw_pkg
    import weai.models.chats.repository as chats_mod_repository
    import weai.utils.tool_approval as tool_approval_module
    import weai.utils.chat_runtime.resource_execution as res_exec_mod
    import weai.utils.mcp.google_workspace_policy as policy_mod
    from weai.utils.tool_approval import pause_for_tool_approval

    monkeypatch.setenv('WEAI_SECRET_KEY', 'test-secret-key-for-approval-preview')
    monkeypatch.setattr(policy_mod, '_key', lambda: b'test-secret-key-for-approval-preview')

    class _FakeGwService:
        async def get_access_token(self, _uid):
            return {'connection_id': 'conn-1', 'generation': 5, 'access_token': 'tok'}

    class _FakeSandboxClient:
        async def fs_read(self, _workspace_id, _path, **_kwargs):
            return {
                'content': json.dumps(
                    [
                        {'op': 'write', 'range': "'Tab1'!B4:C5", 'data': [['Alice', 6], ['Bob', 5]]},
                        {'op': 'write', 'range': "'Tab1'!H4:N4", 'data': [['-', 'Task 1']]},
                    ]
                )
            }

    persisted_calls: list[dict] = []

    async def fake_upsert(_chat_id, _msg_id, data, **_kwargs):
        persisted_calls.append(data)

    async def fake_emitter(_event):
        return None

    monkeypatch.setattr(gw_pkg, 'get_google_workspace_service', lambda: _FakeGwService())
    monkeypatch.setattr(sandbox_mod, 'SandboxClient', _FakeSandboxClient)
    monkeypatch.setattr(chats_mod_repository.Chats, 'upsert_message_to_chat_by_id_and_message_id', staticmethod(fake_upsert))
    async def fake_get_event_emitter(*_args, **_kwargs):
        return fake_emitter

    monkeypatch.setattr(tool_approval_module, 'get_event_emitter', fake_get_event_emitter)
    monkeypatch.setattr(
        res_exec_mod,
        'ResourceAnswerGate',
        lambda _m: SimpleNamespace(present=lambda out: out),
    )

    output = [
        {
            'type': 'function_call',
            'call_id': 'call-1',
            'name': 'gsheets_mutate',
            'arguments': json.dumps(
                {'command': 'batch', 'args': ['sheet-123', '-f', 'work/batch.json'], 'summary': 'Update Tab1'}
            ),
            'status': 'in_progress',
        }
    ]
    metadata = {
        'user_id': 'user-1',
        'tools': {
            'gsheets_mutate': {
                'type': 'gworkspace',
                'google_workspace_service': 'sheets',
                'google_workspace_cli': 'gsheets',
                'google_workspace_namespace': 'mutate',
                'mcp_url': 'cli://google-workspace/gsheets',
            }
        },
    }

    await pause_for_tool_approval('chat-1', 'msg-1', output, {}, metadata)

    saved_item = persisted_calls[0]['output'][0]
    assert saved_item['workspace_batch_preview']['operation_count'] == 2
    assert saved_item['workspace_batch_preview']['ranges'] == ["'Tab1'!B4:C5", "'Tab1'!H4:N4"]
    assert saved_item['workspace_batch_preview']['destructive'] is False
    assert policy_mod.valid_proposal('user-1', 'chat-1', 'msg-1', saved_item) is True


@pytest.mark.asyncio
async def test_get_tool_servers_config_accepts_mcp_entries_without_optional_fields_and_none(monkeypatch):
    from weai.models.config import Config
    from weai.routers.configs import ToolServersConfigForm, get_tool_servers_config

    mcp_connections = [
        {
            'url': 'https://sheetsmcp.googleapis.com/mcp/v1',
            'type': 'mcp',
            'auth_type': 'oauth_2.1',
            'config': {'enable': True},
        }
    ]
    validated = ToolServersConfigForm(TOOL_SERVER_CONNECTIONS=mcp_connections)
    assert validated.TOOL_SERVER_CONNECTIONS[0].path == ''
    assert validated.TOOL_SERVER_CONNECTIONS[0].key is None

    async def fake_get_none(key, default=None, db=None):
        assert key == 'tool_server.connections'
        return None

    monkeypatch.setattr(Config, 'get', staticmethod(fake_get_none))
    res = await get_tool_servers_config(SimpleNamespace(), user=SimpleNamespace(id='admin', role='admin'))
    assert res == {'TOOL_SERVER_CONNECTIONS': []}
    assert ToolServersConfigForm(**res).TOOL_SERVER_CONNECTIONS == []


def test_build_drive_files_query_handles_views_folders_types_and_escaping():
    from weai.documents.routes import _build_drive_files_query

    q_recent = _build_drive_files_query(view='recent')
    assert 'trashed = false' in q_recent
    assert "mimeType != 'application/vnd.google-apps.folder'" in q_recent

    q_my_drive_sheets = _build_drive_files_query(view='my_drive', file_type='sheets')
    assert "'root' in parents" in q_my_drive_sheets
    assert 'application/vnd.google-apps.spreadsheet' in q_my_drive_sheets
    assert 'application/vnd.google-apps.folder' in q_my_drive_sheets

    q_search = _build_drive_files_query(view='recent', q="O'Reilly\\Docs", file_type='pdf')
    assert "name contains 'O\\'Reilly\\\\Docs'" in q_search
    assert "mimeType = 'application/pdf'" in q_search
    assert 'application/vnd.google-apps.folder' not in q_search

    q_folder = _build_drive_files_query(view='my_drive', folder_id='folder-123')
    assert "'folder-123' in parents" in q_folder


@pytest.mark.asyncio
async def test_drive_files_and_picker_token_endpoints(monkeypatch):
    import httpx

    import weai.documents.routes as doc_routes
    import weai.integrations.google_workspace.registry as gw_reg
    from weai.models.config import Config

    class _FakeGwService:
        async def get_access_token(self, _uid):
            return {
                'access_token': 'tok-123',
                'expires_at': 1999999999,
                'account_email': 'user@example.com',
            }

    async def fake_scope_profile(db=None):
        return 'full'

    async def fake_config_get(key, default=None, db=None):
        return '' if key == 'google_drive.app_id' else default

    monkeypatch.setenv('GOOGLE_DRIVE_APP_ID', '990347055283')
    monkeypatch.setattr(doc_routes, 'get_google_workspace_service', lambda: _FakeGwService())
    monkeypatch.setattr(gw_reg, 'active_scope_profile', fake_scope_profile)
    monkeypatch.setattr(Config, 'get', staticmethod(fake_config_get))

    token_resp = await doc_routes.drive_picker_token(
        request=SimpleNamespace(),
        user=SimpleNamespace(id='u-1'),
        db=None,
    )
    token_body = json.loads(token_resp.body)
    assert token_resp.status_code == 200
    assert token_body['scope_profile'] == 'full'
    assert token_body['app_id'] == '990347055283'

    captured_calls: list[tuple[str, dict]] = []

    class _FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, headers=None, params=None):
            captured_calls.append((url, dict(params or {})))
            if url.endswith('/drives'):
                data = {'drives': [{'id': 'drv-1', 'name': 'Team Drive'}]}
            else:
                data = {
                    'files': [
                        {
                            'id': 'file-1',
                            'name': 'Budget',
                            'mimeType': 'application/vnd.google-apps.spreadsheet',
                            'modifiedTime': '2026-12-03T10:00:00Z',
                            'webViewLink': 'https://docs.google.com/spreadsheets/d/file-1/edit',
                            'owners': [{'displayName': 'Alice'}],
                        }
                    ],
                    'nextPageToken': 'next-2',
                }
            return SimpleNamespace(status_code=200, text='', json=lambda: data)

    monkeypatch.setattr(httpx, 'AsyncClient', _FakeAsyncClient)

    files_resp = await doc_routes.list_drive_files(
        view='recent',
        file_type='sheets',
        user=SimpleNamespace(id='u-1'),
        db=None,
    )
    files_body = json.loads(files_resp.body)
    assert files_resp.status_code == 200
    assert files_body['next_page_token'] == 'next-2'
    assert files_body['items'][0]['id'] == 'file-1'
    assert files_body['items'][0]['owner'] == 'Alice'
    assert files_body['scope_profile'] == 'full'

    drives_resp = await doc_routes.list_drive_files(
        view='shared_drives',
        user=SimpleNamespace(id='u-1'),
        db=None,
    )
    drives_body = json.loads(drives_resp.body)
    assert drives_body['items'][0]['is_shared_drive'] is True
    assert drives_body['items'][0]['drive_id'] == 'drv-1'
