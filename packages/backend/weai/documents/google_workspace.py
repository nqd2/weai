"""Document-owned native Workspace preview and frozen revision synchronization.

Only canonical supported edits cross this bridge. Raw MCP writes never do.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import re

from fastapi import HTTPException
from sqlalchemy import select

from weai.integrations.google_workspace import get_google_workspace_service, official_google_service
from weai.internal.db import AsyncSessionLocal

from .drive import Gateway, NATIVE_TO_OFFICE
from .models import Document
from .storage import ObjectStore

SERVICES = {
    'docs': ('application/vnd.google-apps.document', 'documentId', 'read_doc', 'update_doc'),
    'sheets': ('application/vnd.google-apps.spreadsheet', 'spreadsheetId', 'get_spreadsheet', 'update_spreadsheet'),
    'slides': ('application/vnd.google-apps.presentation', 'presentationId', 'read_presentation', 'update_presentation'),
}
MAX_RESULT_CHARS = 20 * 1024 * 1024


def _deny(message, code='unsupported_workspace_edit', status=422):
    raise HTTPException(status, {'code': code, 'message': message})


def _keys(value, allowed):
    if not isinstance(value, dict) or set(value) - set(allowed):
        _deny('This edit includes unsupported fields; use the supported document operations.')


def _value(value):
    if not isinstance(value, (str, int, float, bool)) or (isinstance(value, str) and value.startswith('=')):
        _deny('Only literal cell values are supported; formulas cannot be synchronized.')
    if isinstance(value, float) and not math.isfinite(value):
        _deny('Cell numbers must be finite.')
    return value


def _a1(value):
    from openpyxl.utils.cell import column_index_from_string
    if not isinstance(value, str):
        _deny('Provide an explicit sheet name and A1 range.')
    match = re.fullmatch(r"(?:'((?:[^']|'')+)'|([^'!]+))!([A-Z]+)([1-9][0-9]*)(?::([A-Z]+)([1-9][0-9]*))?", value)
    if not match:
        _deny('Provide an explicit sheet name and bounded A1 range.')
    name = (match[1] or match[2]).replace("''", "'")
    col, row = column_index_from_string(match[3]), int(match[4])
    end_col, end_row = column_index_from_string(match[5] or match[3]), int(match[6] or match[4])
    if col > end_col or row > end_row or end_col > 16384 or end_row > 1048576:
        _deny('Invalid cell range.')
    return name, col, row, end_col, end_row


def _values_operations(arguments, *, append=False):
    from openpyxl.utils.cell import get_column_letter
    _keys(arguments, {'range', 'values', 'spreadsheetId', 'valueInputOption', 'majorDimension'})
    if arguments.get('valueInputOption', 'RAW') != 'RAW' or arguments.get('majorDimension', 'ROWS') != 'ROWS':
        _deny('Only literal row values are supported.')
    name, col, row, end_col, end_row = _a1(arguments.get('range'))
    values = arguments.get('values')
    if not isinstance(values, list) or not values or len(values) > 100:
        _deny('Provide a bounded array of rows.')
    operations = []
    for r, cells in enumerate(values):
        if not isinstance(cells, list) or not cells or len(cells) > 100:
            _deny('Provide a bounded array of cells.')
        if append:
            if col != 1:
                _deny('Append row requires a range beginning in column A.')
            operations.append({'op': 'append_row', 'sheet': name, 'values': [_value(v) for v in cells]})
        else:
            if row + r > end_row or col + len(cells) - 1 > end_col:
                _deny('Values exceed the explicit reviewed range.')
            operations.extend({'op': 'set_cell', 'sheet': name, 'cell': f'{get_column_letter(col+c)}{row+r}',
                               'value': _value(v)} for c, v in enumerate(cells))
    return operations


def decode_operations(service, tool_name, arguments, *, snapshot=None):
    """Decode an allowlisted semantic subset, discarding no raw request fields."""
    if service not in SERVICES or not isinstance(arguments, dict):
        _deny('Unsupported Workspace service or arguments.')
    try:
        size = len(json.dumps(arguments, allow_nan=False))
    except (ValueError, TypeError):
        _deny('Invalid JSON edit arguments.')
    if size > 95_000:
        _deny('Edit arguments exceed the preparation limit.', status=413)
    if service == 'sheets' and tool_name in {'update_values', 'append_values'}:
        operations = _values_operations(arguments, append=tool_name == 'append_values')
    elif service == 'sheets' and tool_name == 'batch_update_values':
        _keys(arguments, {'spreadsheetId', 'data', 'valueInputOption'})
        if arguments.get('valueInputOption', 'RAW') != 'RAW' or not isinstance(arguments.get('data'), list):
            _deny('Only literal batch cell values are supported.')
        operations = [op for item in arguments['data'] for op in _values_operations(item)]
    else:
        if tool_name != SERVICES[service][3]:
            _deny('This native edit cannot be represented by the supported document operations.')
        _keys(arguments, {SERVICES[service][1], 'requests', 'writeControl'})
        if 'writeControl' in arguments:
            _keys(arguments['writeControl'], {'requiredRevisionId'})
        requests = arguments.get('requests')
        if not isinstance(requests, list) or not 1 <= len(requests) <= 100:
            _deny('Provide 1 to 100 supported edit requests.')
        operations = []
        for request in requests:
            if not isinstance(request, dict) or len(request) != 1:
                _deny('Each native edit must contain exactly one operation.')
            kind, payload = next(iter(request.items()))
            if kind == 'replaceAllText' and service in {'docs', 'slides'}:
                _keys(payload, {'containsText', 'replaceText'})
                criteria = payload.get('containsText')
                _keys(criteria, {'text', 'matchCase', 'searchByRegex'})
                if criteria.get('matchCase') is not True or criteria.get('searchByRegex', False) is not False:
                    _deny('Only case-sensitive literal replacement is supported.')
                if not isinstance(criteria.get('text'), str) or not criteria['text'] or not isinstance(payload.get('replaceText'), str):
                    _deny('Replacement requires nonempty find text and string replacement.')
                operations.append({'op': 'replace_text', 'find': criteria['text'], 'replace': payload['replaceText']})
            elif kind == 'insertText' and service == 'docs':
                _keys(payload, {'endOfSegmentLocation', 'text'})
                if payload.get('endOfSegmentLocation') != {} or not isinstance(payload.get('text'), str):
                    _deny('Only appending a paragraph to the document body is supported.')
                operations.append({'op': 'append_paragraph', 'text': payload['text'].removeprefix('\n')})
            elif kind == 'createSlide' and service == 'slides':
                if payload not in ({}, {'slideLayoutReference': {'predefinedLayout': 'BLANK'}}):
                    _deny('Only appending a blank slide is supported.')
                operations.append({'op': 'add_slide', 'layout': 6})
            elif kind == 'addSheet' and service == 'sheets':
                _keys(payload, {'properties'})
                properties = payload.get('properties')
                _keys(properties, {'title'})
                if not isinstance(properties.get('title'), str) or not properties['title']:
                    _deny('New sheet requires a title.')
                operations.append({'op': 'add_sheet', 'name': properties['title']})
            elif kind in {'updateCells', 'appendCells'} and service == 'sheets':
                _keys(payload, {'start', 'rows', 'fields'} if kind == 'updateCells' else {'sheetId', 'rows', 'fields'})
                if payload.get('fields') != 'userEnteredValue':
                    _deny('Cell formatting and formulas are not supported.')
                start = payload.get('start', {})
                _keys(start, {'sheetId', 'rowIndex', 'columnIndex'})
                sheet_id = start.get('sheetId') if kind == 'updateCells' else payload.get('sheetId')
                sheets = (snapshot or {}).get('sheets', [])
                name = next((s['properties']['title'] for s in sheets if s.get('properties', {}).get('sheetId') == sheet_id), None)
                if not name:
                    _deny('Native sheet ID could not be verified in the imported snapshot.')
                from openpyxl.utils.cell import get_column_letter
                for r, row_data in enumerate(payload.get('rows', [])):
                    _keys(row_data, {'values'})
                    values = []
                    for cell in row_data.get('values', []):
                        _keys(cell, {'userEnteredValue'})
                        value = cell.get('userEnteredValue')
                        _keys(value, {'stringValue', 'numberValue', 'boolValue'})
                        if len(value) != 1:
                            _deny('Cell value must contain one literal value.')
                        values.append(_value(next(iter(value.values()))))
                    if kind == 'appendCells':
                        operations.append({'op': 'append_row', 'sheet': name, 'values': values})
                    else:
                        ri, ci = start.get('rowIndex', 0), start.get('columnIndex', 0)
                        if type(ri) is not int or type(ci) is not int or min(ri, ci) < 0:
                            _deny('Invalid cell coordinate.')
                        operations.extend({'op': 'set_cell', 'sheet': name, 'cell': f'{get_column_letter(ci+c+1)}{ri+r+1}',
                                           'value': value} for c, value in enumerate(values))
            else:
                _deny(f'Native operation {kind} cannot be synchronized safely.')
    if not 1 <= len(operations) <= 100:
        _deny('Provide 1 to 100 supported document operations.')
    return operations


def parse_mcp_result(raw):
    if not isinstance(raw, dict) or raw.get('isError'):
        _deny('Google returned an unsuccessful native response.', 'workspace_provider_error', 502)
    if len(json.dumps(raw)) > MAX_RESULT_CHARS:
        _deny('Google native result exceeds the document import limit.', status=413)
    payload = raw.get('structuredContent')
    if payload is None:
        blocks = raw.get('content', [])
        texts = [block['text'] for block in blocks if isinstance(block, dict) and block.get('type') == 'text']
        if len(texts) != 1:
            _deny('Google native response must contain one JSON result.', 'workspace_provider_error', 502)
        try:
            payload = json.loads(texts[0])
        except (ValueError, TypeError):
            _deny('Google native response is not JSON.', 'workspace_provider_error', 502)
    if not isinstance(payload, dict):
        _deny('Google native response is not an object.', 'workspace_provider_error', 502)
    # Google's ReadDoc/ReadPresentation/GetSpreadsheet response wraps the resource.
    return payload['content'] if isinstance(payload.get('content'), dict) else payload


async def authorize_service(user_id, service):
    """Read current user and official connection permissions for every operation."""
    from weai.models.config import Config
    from weai.models.users import Users
    from weai.utils.access_control import has_connection_access
    user = await Users.get_user_by_id(user_id)
    if user is None or user.role not in {'user', 'admin'}:
        _deny('Workspace actor is no longer approved.', 'workspace_access_revoked', 403)
    matches = [c for c in await Config.get('tool_server.connections', []) or []
               if official_google_service(c) == service and (c.get('config') or {}).get('enable')]
    if len(matches) != 1 or not await has_connection_access(user, matches[0]):
        _deny('Workspace connection access is unavailable.', 'workspace_access_revoked', 403)
    return user


async def call_native(user_id, service, tool_name, arguments, token, *, expected_binding=None):
    from weai.utils.mcp.client import MCPClient, OAuthTokenAuth
    await authorize_service(user_id, service)
    async def current_headers():
        await authorize_service(user_id, service)
        current = await get_google_workspace_service().get_access_token(user_id)
        if expected_binding and any(current.get(k) != expected_binding.get(k)
                                    for k in ('connection_id', 'generation', 'account_email')):
            _deny('Google connection changed before the request was sent.', 'workspace_binding_changed', 409)
        return {'Authorization': f"Bearer {current['access_token']}"}
    client = MCPClient(server_name=f'google-{service}')
    try:
        await asyncio.wait_for(client.connect(f'https://{service}mcp.googleapis.com/mcp/v1',
                                              auth=OAuthTokenAuth(current_headers)), 60)
        return await asyncio.wait_for(client.call_tool_raw(tool_name, arguments), 90)
    finally:
        await client.disconnect()


async def read_native(user_id, service, file_id, token, *, expected_binding=None):
    _, field, name, _ = SERVICES[service]
    arguments = {field: file_id}
    if service == 'slides':
        arguments['fields'] = ['presentationId', 'revisionId']
    if service == 'sheets':
        arguments['includeGridData'] = False
    result = parse_mcp_result(await call_native(user_id, service, name, arguments, token, expected_binding=expected_binding))
    if result.get(field) != file_id:
        _deny('Native response does not match the exact selected file.', 'workspace_target_mismatch', 502)
    revision = result.get('revisionId')
    if not isinstance(revision, str) or not revision:
        _deny('Google did not supply a native revision ID. Writes are blocked; re-pick or use read/export.',
              'workspace_revision_capability_missing', 409)
    return result


async def freeze_binding(user_id, doc, *, grant=None, snapshot=None):
    grant = grant or await get_google_workspace_service().get_access_token(user_id)
    service = next((s for s, values in SERVICES.items() if values[0] == doc.drive_mime_type), 'drive')
    await authorize_service(user_id, service)
    metadata = await Gateway().call('metadata', access_token=grant['access_token'], file_id=doc.drive_file_id)
    if metadata.get('id') != doc.drive_file_id or not metadata.get('capabilities', {}).get('canEdit'):
        _deny('The current actor cannot edit this exact Google file. Re-pick it to grant access.', 'workspace_access_revoked', 403)
    if not metadata.get('version') or str(metadata['version']) != doc.drive_version:
        _deny('Google file changed since import; import a fresh snapshot before preview.', 'workspace_revision_conflict', 409)
    binding = {key: grant[key] for key in ('connection_id', 'generation', 'account_email')}
    binding.update(actor_user_id=user_id, file_id=doc.drive_file_id, service=service,
                   drive_version=str(metadata.get('version', '')))
    if service != 'drive':
        snapshot = snapshot or await read_native(user_id, service, doc.drive_file_id, grant['access_token'], expected_binding=grant)
        binding['required_revision_id'] = snapshot['revisionId']
        if service == 'sheets':
            binding['sheets'] = [s['properties'] for s in snapshot.get('sheets', []) if 'properties' in s]
    return binding


async def validate_binding(binding, user_id, doc, *, check_remote=True, db=None):
    if not isinstance(binding, dict) or binding.get('actor_user_id') != user_id or binding.get('file_id') != doc.drive_file_id:
        _deny('Create a new preview with the approving actor connection.', 'workspace_binding_mismatch', 409)
    service = binding.get('service')
    if service not in {*SERVICES, 'drive'}:
        _deny('Workspace service binding is invalid.', 'workspace_binding_mismatch', 409)
    await authorize_service(user_id, service)
    grant = await get_google_workspace_service().get_access_token(user_id)
    if any(grant.get(k) != binding.get(k) for k in ('connection_id', 'generation', 'account_email')):
        _deny('Google account connection changed; create and approve a new preview.', 'workspace_binding_changed', 409)
    if check_remote:
        metadata = await Gateway().call('metadata', access_token=grant['access_token'], file_id=doc.drive_file_id)
        if metadata.get('id') != doc.drive_file_id or not metadata.get('capabilities', {}).get('canEdit'):
            _deny('The approving actor no longer has edit access.', 'workspace_access_revoked', 403)
        if str(metadata.get('version', '')) != binding.get('drive_version'):
            _deny('Google file changed after preview; create a new preview.', 'workspace_revision_conflict', 409)
        if service != 'drive':
            current = await read_native(user_id, service, doc.drive_file_id, grant['access_token'], expected_binding=grant)
            if current['revisionId'] != binding.get('required_revision_id'):
                _deny('Google native revision changed after preview; create a new preview.', 'workspace_revision_conflict', 409)
    if db is not None and db.bind.dialect.name == 'postgresql':
        from weai.integrations.google_workspace.models import WorkspaceConnection
        connection = await db.scalar(select(WorkspaceConnection).where(
            WorkspaceConnection.user_id == user_id).with_for_update().execution_options(populate_existing=True))
        if connection is None or connection.state != 'connected' or any(
            getattr(connection, key) != binding.get(key) for key in ('connection_id', 'generation', 'account_email')
        ):
            _deny('Google account connection changed; create a new preview.', 'workspace_binding_changed', 409)
    return grant


def native_write_arguments(binding, operations):
    service = binding.get('service')
    if service not in SERVICES or not binding.get('required_revision_id'):
        _deny('Native writes require the approved remote revision.', 'workspace_revision_capability_missing', 409)
    requests = []
    for op in operations:
        kind = op.get('op')
        if kind == 'replace_text' and service in {'docs', 'slides'}:
            requests.append({'replaceAllText': {'containsText': {'text': op['find'], 'matchCase': True}, 'replaceText': op['replace']}})
        elif kind == 'append_paragraph' and service == 'docs' and 'style' not in op:
            requests.append({'insertText': {'endOfSegmentLocation': {}, 'text': '\n' + op['text']}})
        elif kind == 'add_slide' and service == 'slides' and op.get('layout', 6) == 6:
            requests.append({'createSlide': {'slideLayoutReference': {'predefinedLayout': 'BLANK'}}})
        elif kind == 'add_sheet' and service == 'sheets':
            requests.append({'addSheet': {'properties': {'title': op['name']}}})
        elif kind in {'set_cell', 'append_row'} and service == 'sheets':
            from openpyxl.utils.cell import coordinate_to_tuple
            sheet_id = next((s['sheetId'] for s in binding.get('sheets', []) if s.get('title') == op.get('sheet')), None)
            if sheet_id is None:
                _deny('Sheet does not exist in the approved snapshot.')
            def cell(v):
                _value(v)
                return {'userEnteredValue': {'boolValue' if isinstance(v, bool) else 'numberValue' if isinstance(v, (int, float)) else 'stringValue': v}}
            if kind == 'set_cell':
                if any(k in op for k in ('number_format', 'bold', 'fill')):
                    _deny('Formatting is unsupported for native synchronization.')
                row, col = coordinate_to_tuple(op['cell'])
                requests.append({'updateCells': {'start': {'sheetId': sheet_id, 'rowIndex': row-1, 'columnIndex': col-1},
                                                'rows': [{'values': [cell(op['value'])]}], 'fields': 'userEnteredValue'}})
            else:
                requests.append({'appendCells': {'sheetId': sheet_id, 'rows': [{'values': [cell(v) for v in op['values']]}],
                                                'fields': 'userEnteredValue'}})
        else:
            _deny('Approved operations cannot be synchronized by the native bridge.')
    if not requests or len(requests) > 100:
        _deny('Provide 1 to 100 native operations.')
    _, field, _, name = SERVICES[service]
    arguments = {field: binding['file_id'], 'requests': requests,
                 'writeControl': {'requiredRevisionId': binding['required_revision_id']}}
    if len(json.dumps(arguments, allow_nan=False)) > 95_000:
        _deny('Translated native edit exceeds the preparation limit.', status=413)
    return name, arguments


async def preview_mcp_edit(user, service, tool_name, arguments):
    """Import with the actor grant, then stage an authoritative immutable preview."""
    from .service import MAX_BYTES, build_preview, create_document, create_preview
    if service not in SERVICES or not isinstance(arguments, dict):
        _deny('Unsupported native service or arguments.')
    file_id = arguments.get(SERVICES[service][1])
    if not isinstance(file_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,255}', file_id):
        _deny('Provide the exact selected Google file ID.')
    grant = await get_google_workspace_service().get_access_token(user.id)
    snapshot = await read_native(user.id, service, file_id, grant['access_token'], expected_binding=grant)
    operations = decode_operations(service, tool_name, arguments, snapshot=snapshot)
    supplied_revision = (arguments.get('writeControl') or {}).get('requiredRevisionId')
    if supplied_revision is not None and supplied_revision != snapshot['revisionId']:
        _deny('The requested remote revision is stale.', 'workspace_revision_conflict', 409)
    gateway = Gateway()
    metadata = await gateway.call('metadata', access_token=grant['access_token'], file_id=file_id)
    native_mime = SERVICES[service][0]
    if metadata.get('id') != file_id or metadata.get('mimeType') != native_mime or not metadata.get('capabilities', {}).get('canEdit'):
        _deny('The selected Google file is inaccessible or has a different type.', 'workspace_access_revoked', 403)
    if int(metadata.get('size') or 0) > MAX_BYTES:
        _deny('Google file exceeds the document import limit.', status=413)
    downloaded = await gateway.call('download', access_token=grant['access_token'], file_id=file_id,
                                    mime_type=native_mime, max_bytes=MAX_BYTES)
    try:
        content = base64.b64decode(downloaded['content_b64'], validate=True)
    except (ValueError, KeyError, TypeError):
        _deny('Google export response is invalid.', 'workspace_provider_error', 502)
    if len(content) > MAX_BYTES:
        _deny('Google export exceeds the document import limit.', status=413)
    checked = await read_native(user.id, service, file_id, grant['access_token'], expected_binding=grant)
    if checked['revisionId'] != snapshot['revisionId']:
        _deny('Google file changed while its preview snapshot was imported.', 'workspace_revision_conflict', 409)
    drive_version = str(metadata.get('version') or '')
    if not drive_version:
        _deny('Google did not supply a Drive file version. Writes are blocked; re-pick or use read/export.',
              'workspace_revision_capability_missing', 409)
    checked_metadata = await gateway.call('metadata', access_token=grant['access_token'], file_id=file_id)
    if str(checked_metadata.get('version') or '') != drive_version:
        _deny('Google file changed while its preview snapshot was imported.', 'workspace_revision_conflict', 409)
    source = 'workspace:' + hashlib.sha256(json.dumps(
        [user.id, grant['connection_id'], grant['generation'], file_id, snapshot['revisionId'], drive_version],
        separators=(',', ':'),
    ).encode()).hexdigest()
    async with AsyncSessionLocal() as db:
        doc = await create_document(db, ObjectStore(), user.id, metadata['name'] + NATIVE_TO_OFFICE[native_mime][1],
                                    content, drive_file_id=file_id, drive_mime_type=native_mime,
                                    drive_version=drive_version, source_file_id=source)
        binding = await freeze_binding(user.id, doc, grant=grant, snapshot=snapshot)
        preview = await create_preview(db, doc, user.id, operations, workspace_binding=binding)
        await build_preview(db, ObjectStore(), preview)
        if preview.status != 'ready':
            _deny('The supported edit could not produce a reviewable document preview.', status=422)
        return {'preview_id': preview.id, 'document_id': doc.id, 'status': preview.status,
                'diff': (preview.diff or '')[:12_000], 'approval_required': True,
                'base_revision': preview.base_revision, 'base_sha256': preview.base_sha256,
                'artifact_sha256': preview.artifact_sha256, 'patch_hash': preview.patch_hash,
                'review_url': f'/workspace/documents?document_id={doc.id}'}


async def attach_mcp_preview_to_chat(user, preview_id, chat_id):
    """Publish a preview reference only into a currently owned conversation."""
    from weai.models.chats.repository import Chats
    from .models import Preview, ChatResource
    from .library import accessible_document, set_chat_document_access
    from sqlalchemy.exc import IntegrityError
    async with AsyncSessionLocal() as db:
        if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
            raise HTTPException(404, 'Chat not found')
        preview = await db.scalar(select(Preview).where(Preview.id == preview_id, Preview.owner_id == user.id))
        if preview is None:
            raise HTTPException(404, 'Preview not found')
        document = await accessible_document(db, preview.document_id, user.id, 'read')
        document_id = document.id
        try:
            await set_chat_document_access(db, chat_id, user.id, document_id, True)
        except IntegrityError:
            await db.rollback()
            # A concurrent retry may have attached the same exact reference.
            if not await db.scalar(select(ChatResource.id).where(
                ChatResource.chat_id == chat_id, ChatResource.document_id == document_id)):
                raise
        return {'document_id': document_id, 'preview_id': preview_id, 'chat_id': chat_id}
