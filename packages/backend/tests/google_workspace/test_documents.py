"""Document consumers and the exact, actor-bound native revision bridge."""
import json
import base64
import os
import uuid
import asyncio
import sys
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select, delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture(scope='module')
def event_loop_policy():
    if sys.platform == 'win32':
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


@pytest.mark.asyncio
async def test_picker_uses_shared_actor_grant_and_disables_caching(monkeypatch):
    from weai.documents import routes
    grant = dict(access_token='access', expires_at=1234, account_email='a@example.test',
                 connection_id='connection-a', generation=3, scopes=['drive.file'])
    shared = SimpleNamespace(get_access_token=AsyncMock(return_value=grant))
    monkeypatch.setattr(routes, 'get_google_workspace_service', lambda: shared, raising=False)
    response = await routes.drive_picker_token(user=SimpleNamespace(id='actor'), db=None)
    body = json.loads(response.body)
    assert body['access_token'] == 'access'
    assert body['account_email'] == 'a@example.test'
    assert body['expires_at'] == 1234
    assert 'app_id' in body
    assert response.headers['cache-control'] == 'no-store'
    shared.get_access_token.assert_awaited_once_with('actor')


@pytest.mark.asyncio
async def test_connect_delegates_browser_binding_and_return_context(monkeypatch):
    from starlette.responses import RedirectResponse
    from weai.documents import routes
    request = SimpleNamespace(query_params={'return_to': '/c/chat-1'}, session={})
    user = SimpleNamespace(id='actor')
    async def begin(req, principal, return_to):
        req.session['workspace_browser'] = 'browser-nonce'
        assert principal is user and return_to == '/c/chat-1'
        return RedirectResponse('https://accounts.google.com/authorize')
    monkeypatch.setattr(routes, 'get_google_workspace_service',
                        lambda: SimpleNamespace(begin_authorization=begin), raising=False)
    response = await routes.connect_drive(request, user)
    assert json.loads(response.body)['authorization_url'] == 'https://accounts.google.com/authorize'
    assert request.session['workspace_browser'] == 'browser-nonce'


def test_native_decoder_rejects_unreviewable_raw_requests():
    from weai.documents.google_workspace import decode_operations
    assert decode_operations('docs', 'update_doc', {'documentId': 'file', 'requests': [
        {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'After'}}
    ]}) == [{'op': 'replace_text', 'find': 'Before', 'replace': 'After'}]
    for request in ({'deleteContentRange': {'range': {'startIndex': 1, 'endIndex': 5}}},
                    {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': False}, 'replaceText': 'After'}}):
        with pytest.raises(HTTPException):
            decode_operations('docs', 'update_doc', {'documentId': 'file', 'requests': [request]})


def test_sheets_literal_values_decode_and_formulas_fail_closed():
    from weai.documents.google_workspace import decode_operations
    assert decode_operations('sheets', 'update_values', {
        'spreadsheetId': 'file', 'range': "'Sales team'!B2:C2", 'values': [['00123', 5]],
        'valueInputOption': 'RAW',
    }) == [{'op': 'set_cell', 'sheet': 'Sales team', 'cell': 'B2', 'value': '00123'},
           {'op': 'set_cell', 'sheet': 'Sales team', 'cell': 'C2', 'value': 5}]
    with pytest.raises(HTTPException):
        decode_operations('sheets', 'update_values', {'spreadsheetId': 'file', 'range': 'Sheet1!A1',
                                                    'values': [['=1+1']], 'valueInputOption': 'RAW'})


def test_native_write_control_requires_approved_remote_revision():
    from weai.documents.google_workspace import native_write_arguments
    ops = [{'op': 'append_paragraph', 'text': 'Approved'}]
    binding = {'file_id': 'file', 'service': 'docs', 'required_revision_id': 'frozen-revision'}
    name, args = native_write_arguments(binding, ops)
    assert name == 'update_doc'
    assert args['writeControl'] == {'requiredRevisionId': 'frozen-revision'}
    assert args['documentId'] == 'file'
    with pytest.raises(HTTPException):
        native_write_arguments(dict(binding, required_revision_id=None), ops)


def test_native_preparation_rejects_oversized_translated_operation_before_invocation():
    from weai.documents.google_workspace import native_write_arguments
    with pytest.raises(HTTPException) as rejected:
        native_write_arguments({'file_id': 'file', 'service': 'docs', 'required_revision_id': 'rev'},
                               [{'op': 'append_paragraph', 'text': 'x' * 95_000}])
    assert rejected.value.status_code == 413


def test_patch_hash_binds_remote_target_and_account_generation():
    from weai.documents.revision_integrity import compute_patch_hash
    base = dict(base_revision=1, base_sha256='a' * 64, operations=[{'op': 'add_slide'}], artifact_sha256='b' * 64)
    binding = {'file_id': 'file', 'actor_user_id': 'actor', 'connection_id': 'grant', 'generation': 1,
               'account_email': 'a@example.test', 'required_revision_id': 'rev'}
    first = compute_patch_hash(**base, workspace_binding=binding)
    for key, value in [('file_id', 'other'), ('generation', 2), ('actor_user_id', 'other'),
                       ('required_revision_id', 'other'), ('account_email', 'b@example.test')]:
        assert compute_patch_hash(**base, workspace_binding=dict(binding, **{key: value})) != first


@pytest_asyncio.fixture
async def document_env(monkeypatch, request):
    from docx import Document as Word
    from weai.documents import google_workspace as bridge, worker, resource_indexing
    from weai.documents.models import Document, Folder, Revision, Preview, RevisionApproval, RevisionOutbox, SyncJob, ResourceIndexJob, DocumentChunk, ChatResource
    from weai.documents.service import create_document
    from weai.models.access_grants import AccessGrant
    from weai.models.groups import Group, GroupMember
    from weai.models.users import User
    from weai.models.oauth_sessions import OAuthSession
    from weai.integrations.google_workspace.models import WorkspaceConnection
    import weai.internal.db as database
    monkeypatch.setattr(database, 'DATABASE_ENABLE_SESSION_SHARING', True)
    admin = None
    if getattr(request, 'param', '') == 'postgres':
        url = os.getenv('AGENT_RUNTIME_TEST_POSTGRES_URL')
        if not url:
            pytest.skip('AGENT_RUNTIME_TEST_POSTGRES_URL must reference a disposable test database')
        parsed = make_url(url)
        assert parsed.get_backend_name() == 'postgresql'
        parsed = parsed.set(drivername='postgresql+psycopg')
        admin = create_async_engine(parsed)
        schema = 'gw_documents_' + uuid.uuid4().hex
        async with admin.begin() as c:
            await c.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(parsed.update_query_dict({'options': '-csearch_path=' + schema}))
    else:
        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as c:
        await c.run_sync(lambda s: Document.metadata.create_all(s, tables=[x.__table__ for x in
            [Folder, Document, Revision, Preview, RevisionApproval, RevisionOutbox, SyncJob, ResourceIndexJob, DocumentChunk,
             AccessGrant, Group, GroupMember, User, OAuthSession, WorkspaceConnection, ChatResource]]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions.begin() as db:
        db.add(User(id='actor', name='Actor', role='user', email='actor@example.test',
                    created_at=1, updated_at=1, last_active_at=1))
        await db.flush()
        db.add(WorkspaceConnection(user_id='actor', connection_id='actor-connection', generation=1,
                                    state='connected', account_email='actor@example.test', scopes=['drive.file']))
    class Store:
        def __init__(self): self.objects = {}
        async def get(self, key): return self.objects[key]
        async def put(self, key, content, mime_type): self.objects[key] = content
    store = Store()
    grant = dict(access_token='actor-token', connection_id='actor-connection', generation=1,
                 account_email='actor@example.test', expires_at=9999)
    state = dict(revision='remote-1', version='1', can_edit=True, writes=[], uncertain=False)
    async def call_native(actor, service, name, arguments, token, *, expected_binding=None):
        assert actor == 'actor' and token == 'actor-token'
        if name == 'read_doc':
            return {'structuredContent': {'content': {'documentId': 'file-1', 'revisionId': state['revision']}}}
        if name == 'update_doc':
            state['writes'].append((name, arguments))
            if state['uncertain']: raise TimeoutError('connection lost after send')
            state.update(revision=f'remote-{len(state["writes"])+1}', version=str(len(state['writes'])+1))
            return {'structuredContent': {'writeControl': {'requiredRevisionId': state['revision']}}}
        raise AssertionError(name)
    class Gateway:
        async def call(self, route, **kwargs):
            assert kwargs['access_token'] == 'actor-token' and kwargs['file_id'] == 'file-1'
            if route == 'metadata':
                return {'id': 'file-1', 'version': state['version'], 'name': 'Report',
                        'mimeType': state.get('mime_type', bridge.SERVICES['docs'][0]), 'capabilities': {'canEdit': state['can_edit']}}
            if route == 'download': return {'content_b64': base64.b64encode(content).decode()}
            raise AssertionError('No raw REST write allowed: ' + route)
    word = Word(); word.add_paragraph('Before'); buffer = BytesIO(); word.save(buffer); content = buffer.getvalue()
    monkeypatch.setattr(bridge, 'get_google_workspace_service', lambda: SimpleNamespace(get_access_token=AsyncMock(side_effect=lambda actor: dict(grant))))
    monkeypatch.setattr(bridge, 'authorize_service', AsyncMock(return_value=SimpleNamespace(id='actor', role='user')))
    monkeypatch.setattr(bridge, 'call_native', call_native)
    monkeypatch.setattr(bridge, 'Gateway', Gateway)
    monkeypatch.setattr(bridge, 'AsyncSessionLocal', sessions)
    monkeypatch.setattr(bridge, 'ObjectStore', lambda: store)
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)
    monkeypatch.setattr(worker, 'ObjectStore', lambda: store)
    monkeypatch.setattr(worker, 'Gateway', Gateway)
    monkeypatch.setattr(resource_indexing, 'resource_index_worker_enabled', lambda: True)
    async with sessions() as db:
        doc = await create_document(db, store, 'actor', 'Report.docx', content, drive_file_id='file-1',
                                    drive_mime_type=bridge.SERVICES['docs'][0], drive_version='1')
    yield SimpleNamespace(sessions=sessions, store=store, doc_id=doc.id, grant=grant, state=state, bridge=bridge, gateway=Gateway)
    await engine.dispose()
    if admin:
        async with admin.begin() as c:
            await c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def _preview(env):
    from weai.documents.models import Document
    from weai.documents.service import create_preview, build_preview
    async with env.sessions() as db:
        doc = await db.get(Document, env.doc_id)
        preview = await create_preview(db, doc, 'actor', [{'op': 'replace_text', 'find': 'Before', 'replace': 'After'}])
        await build_preview(db, env.store, preview)
        return preview


def _approval(preview):
    return {k: getattr(preview, k) for k in ('base_revision', 'base_sha256', 'artifact_sha256', 'patch_hash')}


@pytest.mark.asyncio
@pytest.mark.parametrize('document_env', ['sqlite', 'postgres'], indirect=True)
async def test_native_commit_is_local_then_worker_uses_frozen_actor_revision(document_env):
    from weai.documents import worker
    from weai.documents.models import Document, SyncJob
    from weai.documents.revision_service import commit_preview
    env = document_env
    preview = await _preview(env)
    async with env.sessions() as db:
        revision, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        assert job.workspace_binding['actor_user_id'] == 'actor'
        assert (await db.get(Document, env.doc_id)).current_revision == 2
        assert job.status == 'pending' and env.state['writes'] == []
        job_id = job.id
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        assert (await db.get(SyncJob, job_id)).status == 'synced'
    assert env.state['writes'][0][1]['writeControl'] == {'requiredRevisionId': 'remote-1'}


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['generation', 'revoked', 'remote', 'actor', 'expiry', 'hash'])
async def test_native_commit_rejects_changed_authority_or_patch_without_consuming_approval(document_env, change):
    from weai.documents.models import Document, Preview, RevisionApproval, now
    from weai.documents.revision_service import commit_preview
    env = document_env
    preview = await _preview(env)
    approval = _approval(preview)
    if change == 'generation': env.grant['generation'] = 2
    if change == 'revoked': env.state['can_edit'] = False
    if change == 'remote': env.state['revision'] = 'other'
    async with env.sessions() as db:
        stored = await db.get(Preview, preview.id)
        if change == 'expiry': stored.created_at = now() - timedelta(minutes=16)
        if change == 'actor': stored.workspace_binding = dict(stored.workspace_binding, actor_user_id='owner')
        if change == 'hash': stored.operations = [{'op': 'append_paragraph', 'text': 'Unreviewed'}]
        await db.commit()
        with pytest.raises(HTTPException) as rejected:
            await commit_preview(db, env.store, 'actor', preview.id, approval=approval)
        if change in {'generation', 'revoked', 'remote', 'actor'}:
            assert rejected.value.detail['code'] == {'generation': 'workspace_binding_changed',
                'revoked': 'workspace_access_revoked', 'remote': 'workspace_revision_conflict',
                'actor': 'workspace_binding_mismatch'}[change]
        await db.rollback()
        assert (await db.get(Document, env.doc_id)).current_revision == 1
        assert not list(await db.scalars(select(RevisionApproval)))
    assert env.state['writes'] == []


@pytest.mark.asyncio
async def test_unknown_native_outcome_is_quarantined_and_never_retried(document_env):
    from weai.documents import worker
    from weai.documents.models import SyncJob
    from weai.documents.revision_service import commit_preview
    env = document_env
    preview = await _preview(env)
    async with env.sessions() as db:
        _, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        job_id = job.id
    env.state['uncertain'] = True
    await worker.process_sync(job_id)
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        job = await db.get(SyncJob, job_id)
        assert job.status == 'reconciliation_required'
        assert job.write_started_at is not None
    assert len(env.state['writes']) == 1


@pytest.mark.asyncio
async def test_read_native_missing_revision_capability_blocks_writes(document_env, monkeypatch):
    env = document_env
    monkeypatch.setattr(env.bridge, 'call_native', AsyncMock(return_value={'content': [
        {'type': 'text', 'text': json.dumps({'content': {'spreadsheetId': 'file-1'}})}]}))
    with pytest.raises(HTTPException) as exc:
        await env.bridge.read_native('actor', 'sheets', 'file-1', 'actor-token')
    assert exc.value.detail['code'] == 'workspace_revision_capability_missing'


@pytest.mark.asyncio
async def test_native_preview_requires_snapshot_matching_local_remote_version(document_env):
    env = document_env
    env.state['version'] = '2'
    with pytest.raises(HTTPException) as rejected:
        await _preview(env)
    assert rejected.value.detail['code'] == 'workspace_revision_conflict'


@pytest.mark.asyncio
async def test_native_rollback_stages_actor_bound_compensating_revision(document_env):
    from weai.documents import worker
    from weai.documents.models import Revision, SyncJob
    from weai.documents.revision_service import commit_preview, prepare_rollback_preview
    from weai.documents.edits import extract_text
    env = document_env
    preview = await _preview(env)
    async with env.sessions() as db:
        _, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        job_id = job.id
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        rollback = await prepare_rollback_preview(db, env.store, 'actor', env.doc_id,
                                                 target_revision=1, expected_current_revision=2)
        assert rollback.workspace_binding['required_revision_id'] == 'remote-2'
        assert rollback.operations == [{'op': 'replace_text', 'find': 'After', 'replace': 'Before'}]
        revision, job = await commit_preview(db, env.store, 'actor', rollback.id, approval=_approval(rollback))
        assert revision.number == 3
        assert extract_text(await env.store.get(revision.object_key), 'Report.docx') == 'Before'
        assert len(list(await db.scalars(select(Revision)))) == 3
        assert job.workspace_binding['actor_user_id'] == 'actor'


@pytest.mark.asyncio
async def test_native_mcp_edit_imports_exact_actor_snapshot_and_only_returns_preview(document_env):
    from weai.documents.models import Preview, Document
    env = document_env
    result = await env.bridge.preview_mcp_edit(SimpleNamespace(id='actor'), 'docs', 'update_doc', {
        'documentId': 'file-1', 'requests': [
            {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'After'}}]})
    assert result['approval_required'] is True
    assert result['status'] == 'ready' and 'After' in result['diff']
    assert len(json.dumps(result)) < 14000
    async with env.sessions() as db:
        preview = await db.get(Preview, result['preview_id'])
        assert preview.workspace_binding['actor_user_id'] == 'actor'
        assert preview.workspace_binding['file_id'] == 'file-1'
        assert preview.workspace_binding['required_revision_id'] == 'remote-1'
        assert (await db.get(Document, result['document_id'])).current_revision == 1
    assert env.state['writes'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('revoke', [False, True])
async def test_worker_uses_current_approving_actor_permission_for_shared_resource(document_env, revoke):
    from weai.documents import worker
    from weai.documents.models import Document, Folder, SyncJob
    from weai.documents.revision_service import commit_preview
    from weai.models.access_grants import AccessGrant
    env = document_env
    async with env.sessions() as db:
        doc = await db.get(Document, env.doc_id)
        doc.owner_id = 'different-owner'
        (await db.get(Folder, doc.folder_id)).owner_id = 'different-owner'
        db.add(AccessGrant(id='grant', resource_type='ar_document', resource_id=doc.id,
                           principal_type='user', principal_id='actor', permission='write', created_at=1))
        await db.commit()
    preview = await _preview(env)
    async with env.sessions() as db:
        _, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        job_id = job.id
        if revoke:
            await db.execute(delete(AccessGrant).where(AccessGrant.id == 'grant'))
            await db.commit()
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        assert (await db.get(SyncJob, job_id)).status == ('blocked' if revoke else 'synced')
    assert len(env.state['writes']) == (0 if revoke else 1)


@pytest.mark.asyncio
async def test_worker_rejects_operations_changed_after_authoritative_approval(document_env):
    from weai.documents import worker
    from weai.documents.models import Revision, SyncJob
    from weai.documents.revision_service import commit_preview
    env = document_env
    preview = await _preview(env)
    async with env.sessions() as db:
        revision, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        job_id = job.id
        revision.operations = [{'op': 'append_paragraph', 'text': 'Not approved'}]
        await db.commit()
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        assert (await db.get(SyncJob, job_id)).status == 'blocked'
    assert env.state['writes'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('document_env', ['postgres'], indirect=True)
async def test_publication_rechecks_durable_generation_under_postgres_lock(document_env):
    from weai.integrations.google_workspace.models import WorkspaceConnection
    from weai.documents.revision_service import commit_preview
    from weai.documents.models import RevisionApproval
    env = document_env
    preview = await _preview(env)
    # Simulate invalidation immediately after the service issued an access token.
    async with env.sessions.begin() as db:
        (await db.get(WorkspaceConnection, 'actor')).generation = 2
    async with env.sessions() as db:
        with pytest.raises(HTTPException) as rejected:
            await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        assert rejected.value.detail['code'] == 'workspace_binding_changed'
        assert not list(await db.scalars(select(RevisionApproval)))


@pytest.mark.asyncio
async def test_attach_native_preview_to_chat_checks_actor_and_chat_ownership(document_env, monkeypatch):
    from weai.models.chats.repository import Chats
    from weai.documents.models import ChatResource
    env = document_env
    preview = await _preview(env)
    monkeypatch.setattr(Chats, 'get_chat_by_id_and_user_id', AsyncMock(
        side_effect=lambda chat_id, user_id, **kw: SimpleNamespace(id='chat-1')
        if chat_id == 'chat-1' and user_id == 'actor' else None))
    await env.bridge.attach_mcp_preview_to_chat(SimpleNamespace(id='actor'), preview.id, 'chat-1')
    await env.bridge.attach_mcp_preview_to_chat(SimpleNamespace(id='actor'), preview.id, 'chat-1')
    async with env.sessions() as db:
        rows = list(await db.scalars(select(ChatResource)))
        assert len(rows) == 1
        assert rows[0].document_id == env.doc_id and rows[0].granted_by == 'actor'
    with pytest.raises(HTTPException):
        await env.bridge.attach_mcp_preview_to_chat(SimpleNamespace(id='other'), preview.id, 'chat-1')
    with pytest.raises(HTTPException):
        await env.bridge.attach_mcp_preview_to_chat(SimpleNamespace(id='actor'), preview.id, 'other-chat')


@pytest.mark.asyncio
async def test_native_transport_rechecks_frozen_generation_at_actual_http_send(monkeypatch):
    import httpx2
    from weai.documents import google_workspace as bridge
    from weai.utils.mcp import client as mcp
    grant = {'access_token': 'token', 'connection_id': 'connection', 'generation': 1, 'account_email': 'actor@example.test'}
    expected = dict(grant)
    monkeypatch.setattr(bridge, 'get_google_workspace_service', lambda: SimpleNamespace(
        get_access_token=AsyncMock(side_effect=lambda actor: dict(grant))))
    monkeypatch.setattr(bridge, 'authorize_service', AsyncMock())
    class Client:
        def __init__(self, **kw): pass
        async def connect(self, url, headers=None, auth=None):
            # The user disconnected while discovery/connection awaited the network.
            grant['generation'] = 2
            assert auth is not None
            flow = auth.async_auth_flow(httpx2.Request('POST', url, json={'method': 'tools/call'}))
            await anext(flow)
            pytest.fail('A stale credential generation must never reach the transport')
        async def disconnect(self): pass
    monkeypatch.setattr(mcp, 'MCPClient', Client)
    with pytest.raises(HTTPException) as rejected:
        await bridge.call_native('actor', 'docs', 'read_doc', {'documentId': 'file'}, 'token', expected_binding=expected)
    assert rejected.value.detail['code'] == 'workspace_binding_changed'


@pytest.mark.asyncio
@pytest.mark.parametrize('document_env', ['sqlite', 'postgres'], indirect=True)
@pytest.mark.parametrize('drive_kind', ['native', 'binary'])
async def test_second_drive_commit_waits_for_prior_sync_before_publishing(document_env, drive_kind, monkeypatch):
    from weai.documents import worker
    from weai.documents.models import Document, RevisionApproval, SyncJob
    from weai.documents.revision_service import commit_preview
    from weai.documents.service import create_preview, build_preview
    env = document_env
    if drive_kind == 'binary':
        # The same real DOCX artifact is stored as an ordinary binary Drive file.
        async with env.sessions() as db:
            doc = await db.get(Document, env.doc_id)
            doc.drive_mime_type = doc.mime_type
            env.state['mime_type'] = doc.mime_type
            await db.commit()
        env.state['uploads'] = []
        class BinaryGateway(env.gateway):
            async def call(self, route, **payload):
                if route == 'upload':
                    assert payload['access_token'] == 'actor-token'
                    assert payload['file_id'] == 'file-1'
                    assert payload['mime_type'] == env.state['mime_type']
                    env.state['uploads'].append(base64.b64decode(payload['content_b64'], validate=True))
                    env.state['version'] = str(len(env.state['uploads']) + 1)
                    return {'id': 'file-1'}
                return await super().call(route, **payload)
        monkeypatch.setattr(worker, 'Gateway', BinaryGateway)
        monkeypatch.setattr(env.bridge, 'Gateway', BinaryGateway)
    first = await _preview(env)
    async with env.sessions() as db:
        _, first_job = await commit_preview(db, env.store, 'actor', first.id, approval=_approval(first))
        first_job_id = first_job.id
        second = await create_preview(db, await db.get(Document, env.doc_id), 'actor',
                                      [{'op': 'replace_text', 'find': 'After', 'replace': 'Final'}])
        await build_preview(db, env.store, second)
        with pytest.raises(HTTPException) as rejected:
            await commit_preview(db, env.store, 'actor', second.id, approval=_approval(second))
        assert rejected.value.status_code == 409
        assert rejected.value.detail['code'] == 'workspace_sync_pending'
        await db.rollback()
        assert (await db.get(Document, env.doc_id)).current_revision == 2
        assert len(list(await db.scalars(select(RevisionApproval)))) == 1
        assert len(list(await db.scalars(select(SyncJob)))) == 1
        # Retrying the already published revision remains idempotent while sync waits.
        _, retry_job = await commit_preview(db, env.store, 'actor', first.id, approval=_approval(first))
        assert retry_job.id == first_job_id
    await worker.process_sync(first_job_id)
    async with env.sessions() as db:
        assert (await db.get(SyncJob, first_job_id)).status == 'synced'
        fresh = await create_preview(db, await db.get(Document, env.doc_id), 'actor',
                                     [{'op': 'replace_text', 'find': 'After', 'replace': 'Final'}])
        await build_preview(db, env.store, fresh)
        revision, next_job = await commit_preview(db, env.store, 'actor', fresh.id, approval=_approval(fresh))
        assert revision.number == 3
        next_job_id = next_job.id
    await worker.process_sync(next_job_id)
    async with env.sessions() as db:
        jobs = list(await db.scalars(select(SyncJob)))
        assert len(jobs) == 2 and all(job.status == 'synced' for job in jobs)
    assert await worker.claim_sync() is None
    if drive_kind == 'binary':
        from weai.documents.edits import extract_text
        assert [extract_text(content, 'Report.docx') for content in env.state['uploads']] == ['After', 'Final']
        assert env.state['writes'] == []
    else:
        assert [args['writeControl']['requiredRevisionId'] for _, args in env.state['writes']] == ['remote-1', 'remote-2']


@pytest.mark.asyncio
@pytest.mark.parametrize('document_env', ['sqlite', 'postgres'], indirect=True)
async def test_native_rollback_rejects_target_formatting_that_inverse_cannot_restore(document_env):
    from docx import Document as Word
    from weai.documents import worker
    from weai.documents.models import Preview
    from weai.documents.service import create_document
    from weai.documents.revision_service import commit_preview, prepare_rollback_preview
    env = document_env
    original = Word()
    paragraph = original.add_paragraph()
    paragraph.add_run('Be').bold = True
    paragraph.add_run('fore').italic = True
    output = BytesIO(); original.save(output)
    async with env.sessions() as db:
        doc = await create_document(db, env.store, 'actor', 'Rich.docx', output.getvalue(),
                                    drive_file_id='file-1', drive_mime_type=env.bridge.SERVICES['docs'][0], drive_version='1')
        env.doc_id = doc.id
    preview = await _preview(env)
    after = Word(BytesIO(await env.store.get(preview.preview_key)))
    assert [(run.text, run.bold, run.italic) for run in original.paragraphs[0].runs] == [('Be', True, None), ('fore', None, True)]
    assert [(run.text, run.bold, run.italic) for run in after.paragraphs[0].runs if run.text] == [('After', True, None)]
    async with env.sessions() as db:
        _, job = await commit_preview(db, env.store, 'actor', preview.id, approval=_approval(preview))
        job_id = job.id
    await worker.process_sync(job_id)
    async with env.sessions() as db:
        with pytest.raises(HTTPException) as rejected:
            await prepare_rollback_preview(db, env.store, 'actor', env.doc_id,
                                           target_revision=1, expected_current_revision=2)
        assert rejected.value.status_code == 409
        assert rejected.value.detail['code'] == 'native_rollback_artifact_mismatch'
        assert len(list(await db.scalars(select(Preview).where(Preview.document_id == env.doc_id)))) == 1


@pytest.mark.asyncio
async def test_native_preview_replacement_containing_find_matches_approved_native_edit(document_env):
    from weai.documents.models import Preview
    from weai.documents.edits import extract_text
    env = document_env
    result = await env.bridge.preview_mcp_edit(SimpleNamespace(id='actor'), 'docs', 'update_doc', {
        'documentId': 'file-1', 'requests': [
            {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'Before!'}}]})
    async with env.sessions() as db:
        preview = await db.get(Preview, result['preview_id'])
        assert extract_text(await env.store.get(preview.preview_key), 'Report.docx') == 'Before!'
        _, native = env.bridge.native_write_arguments(preview.workspace_binding, preview.operations)
        assert native['requests'] == [{'replaceAllText': {
            'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'Before!'}}]
    assert env.state['writes'] == []


@pytest.mark.asyncio
async def test_native_mcp_edit_imports_fresh_snapshot_when_drive_version_advances_with_same_revision(document_env):
    from weai.documents.models import Document, Preview

    env = document_env
    args = {
        'documentId': 'file-1',
        'requests': [
            {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'After'}}
        ],
    }
    first = await env.bridge.preview_mcp_edit(SimpleNamespace(id='actor'), 'docs', 'update_doc', args)
    assert first['status'] == 'ready'

    # Simulate Google Drive metadata version incrementing while native Docs revisionId stays identical.
    env.state['version'] = '2'
    second = await env.bridge.preview_mcp_edit(SimpleNamespace(id='actor'), 'docs', 'update_doc', args)
    assert second['status'] == 'ready'
    assert second['document_id'] != first['document_id']

    async with env.sessions() as db:
        first_doc = await db.get(Document, first['document_id'])
        second_doc = await db.get(Document, second['document_id'])
        second_preview = await db.get(Preview, second['preview_id'])
        assert first_doc.drive_version == '1'
        assert second_doc.drive_version == '2'
        assert second_preview.workspace_binding['drive_version'] == '2'
        assert second_preview.workspace_binding['required_revision_id'] == 'remote-1'


@pytest.mark.asyncio
async def test_native_mcp_edit_rejects_drive_version_change_mid_download(document_env, monkeypatch):
    env = document_env
    original_call = env.bridge.Gateway.call
    metadata_calls = 0

    async def drifting_call(self, action, **kwargs):
        nonlocal metadata_calls
        if action == 'metadata':
            metadata_calls += 1
            if metadata_calls >= 2:
                env.state['version'] = '99'
        return await original_call(self, action, **kwargs)

    monkeypatch.setattr(env.bridge.Gateway, 'call', drifting_call)
    with pytest.raises(HTTPException) as rejected:
        await env.bridge.preview_mcp_edit(
            SimpleNamespace(id='actor'),
            'docs',
            'update_doc',
            {
                'documentId': 'file-1',
                'requests': [
                    {'replaceAllText': {'containsText': {'text': 'Before', 'matchCase': True}, 'replaceText': 'After'}}
                ],
            },
        )
    assert rejected.value.status_code == 409
    assert rejected.value.detail['code'] == 'workspace_revision_conflict'
