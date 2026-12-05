import asyncio
import base64
import hashlib
import importlib
import os
import sys
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

DRIVE = 'https://www.googleapis.com/auth/drive.file'
ISSUER = 'https://accounts.google.com'
APP = 'https://weai.example'

# Keep the production reader for the constrained-pool regression; ordinary
# provider tests replace config transport with isolated settings.
from weai.models.config import Config as _Config
_real_get_many = _Config.get_many


def test_official_services_require_exact_endpoint():
    from weai.integrations.google_workspace import official_google_service

    for product in ('drive', 'docs', 'sheets', 'slides'):
        url = f'https://{product}mcp.googleapis.com/mcp/v1'
        assert official_google_service({'type': 'mcp', 'url': url}) == product
        for altered in (url + '/', url + '?mirror=1', url.replace('.com/', '.com.example/')):
            assert official_google_service({'type': 'mcp', 'url': altered, 'info': {'id': 'google-drive'}}) is None
        assert official_google_service({'type': 'openapi', 'url': url}) is None


class Google:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.nonce = None
        self.challenge = None
        self.claims = {}
        self.scope = f'openid https://www.googleapis.com/auth/userinfo.email {DRIVE}'
        self.refresh_status = 200
        self.refresh_calls = 0

    def dispatch(self, request):
        if request.url.path == '/oauth2/v3/certs':
            key = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={'keys': [dict(key, kid='g', alg='RS256', use='sig')]})
        assert str(request.url) == 'https://oauth2.googleapis.com/token'
        data = parse_qs(request.content.decode())
        assert data['client_id'] == ['client']
        assert data['client_secret'] == ['client-secret']
        if data['grant_type'] == ['refresh_token']:
            assert data['refresh_token'] == ['refresh-secret']
            self.refresh_calls += 1
            body = {'access_token': 'new-access', 'expires_in': 3600, 'token_type': 'Bearer'}
            if self.refresh_status != 200:
                body = {'error': 'invalid_grant' if self.refresh_status == 400 else 'temporarily_unavailable'}
            return httpx.Response(self.refresh_status, json=body)
        assert data['redirect_uri'] == [APP + '/oauth/clients/mcp:google-drive/callback']
        verifier = data['code_verifier'][0].encode()
        assert base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).decode().rstrip('=') == self.challenge
        now = int(time.time())
        claims = {
            'iss': ISSUER,
            'sub': 'google-user',
            'aud': 'client',
            'iat': now,
            'exp': now + 120,
            'nonce': self.nonce,
            'email': 'verified@example.test',
            'email_verified': True,
            **self.claims,
        }
        return httpx.Response(
            200,
            json={
                'access_token': 'access-secret',
                'refresh_token': 'refresh-secret',
                'expires_in': 3600,
                'scope': self.scope,
                'token_type': 'Bearer',
                'id_token': jwt.encode(claims, self.key, algorithm='RS256', headers={'kid': 'g'}),
            },
        )


@pytest_asyncio.fixture
async def workspace(monkeypatch, tmp_path, request):
    import weai.models.config as config_config
    import weai.config.webui_chat as config_webui_chat
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionService
    from weai.integrations.google_workspace.models import WorkspaceAttempt, WorkspaceConnection
    from weai.internal import db as weai_db
    from weai.models.auths import Auth
    from weai.models.groups import Groups
    from weai.models.oauth_sessions import OAuthSession
    from weai.models.users import User
    from weai.utils.auth import create_token

    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_SECRET', raising=False)
    admin = None
    if getattr(request, 'param', '') == 'postgres':
        if not (disposable := os.getenv('AGENT_RUNTIME_TEST_POSTGRES_URL')):
            pytest.skip('AGENT_RUNTIME_TEST_POSTGRES_URL must name a disposable PostgreSQL database')
        url = make_url(disposable)
        assert url.get_backend_name() == 'postgresql'
        url = url.set(drivername='postgresql+psycopg')
        admin = create_async_engine(url)
        schema = 'gw_test_' + uuid.uuid4().hex
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = url.update_query_dict({'options': '-csearch_path=' + schema})
    else:
        url = f'sqlite+aiosqlite:///{tmp_path / "test.db"}'
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(
            weai_db.Base.metadata.create_all,
            tables=[model.__table__ for model in (User, Auth, OAuthSession, WorkspaceConnection, WorkspaceAttempt)],
        )
    async with factory.begin() as db:
        for name in ('user', 'other'):
            db.add(
                User(
                    id=name,
                    name=name,
                    email=name + '@example.test',
                    role='user',
                    last_active_at=1, updated_at=1, created_at=1,
                    oauth={'google': {'sub': 'google-' + name}},
                )
            )
            db.add(Auth(id=name, email=name + '@example.test', password='unused', active=True, session_stamp='valid'))
    monkeypatch.setattr(weai_db, 'AsyncSessionLocal', factory)
    settings = {
        'oauth.google.client_id': 'client',
        'oauth.google.client_secret': 'client-secret',
        'oauth.google.redirect_uri': APP + '/oauth/google/callback',
        'weai.url': APP,
        'google_drive.enable': True,
        'user.permissions': {'chat': {'file_upload': True}},
        'tool_server.connections': [],
    }
    monkeypatch.setattr(
        config_config.Config, 'get', AsyncMock(side_effect=lambda key, default=None, **kw: settings.get(key, default))
    )
    monkeypatch.setattr(
        config_config.Config, 'get_many', AsyncMock(side_effect=lambda *keys, **kw: {k: settings.get(k) for k in keys})
    )
    monkeypatch.setattr(config_webui_chat, 'CORS_ALLOW_ORIGIN', ['https://ui.example'])
    monkeypatch.setattr(Groups, 'get_groups_by_member_id', AsyncMock(return_value=[]))
    google = Google()
    service = GoogleWorkspaceConnectionService(session_factory=factory, transport=httpx.MockTransport(google.dispatch))
    token = create_token({'id': 'user', 'session_stamp': 'valid', 'typ': 'session'})
    session = {}

    def request(path, params=None, browser=None, bearer=token, origin='https://ui.example'):
        return Request(
            {
                'type': 'http',
                'scheme': 'https',
                'server': ('weai.example', 443),
                'path': path,
                'query_string': urlencode(params or {}).encode(),
                'session': session if browser is None else browser,
                'headers': [
                    (b'host', b'weai.example'),
                    (b'cookie', ('token=' + bearer).encode()),
                    (b'referer', (origin + '/workspace/documents').encode()),
                ],
                'app': SimpleNamespace(state=SimpleNamespace(redis=None)),
            }
        )

    async def begin(return_to='/c/chat-123', **kwargs):
        response = await service.begin_authorization(
            request('/drive/connect', **kwargs), SimpleNamespace(id='user', role='user'), return_to
        )
        params = parse_qs(urlsplit(response.headers['location']).query)
        assert params['code_challenge_method'] == ['S256']
        assert set(params['scope'][0].split()) == {'openid', 'email', 'profile', DRIVE}
        assert params['redirect_uri'] == [APP + '/oauth/clients/mcp:google-drive/callback']
        assert params['access_type'] == ['offline']
        google.nonce, google.challenge = params['nonce'][0], params['code_challenge'][0]
        return params['state'][0]

    async def finish(state, **kwargs):
        return await service.complete_authorization(
            request('/oauth/clients/mcp:google-drive/callback', {'state': state, 'code': 'code'}, **kwargs)
        )

    yield SimpleNamespace(
        service=service,
        factory=factory,
        google=google,
        begin=begin,
        finish=finish,
        settings=settings,
        engine=engine,
        request=request,
    )
    await engine.dispose()
    if admin is not None:
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest.fixture(scope='module')
def event_loop_policy():
    return asyncio.WindowsSelectorEventLoopPolicy() if sys.platform == 'win32' else asyncio.get_event_loop_policy()


@pytest.mark.asyncio
async def test_shared_grant_survives_restart_and_is_isolated_and_encrypted(workspace):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError, GoogleWorkspaceConnectionService
    from weai.integrations.google_workspace.models import WorkspaceAttempt
    from weai.models.oauth_sessions import OAuthSession

    w = workspace
    state = await w.begin()
    async with w.factory() as db:
        attempt = await db.scalar(select(WorkspaceAttempt))
        assert 595 <= attempt.expires_at - int(time.time()) <= 600
        assert state not in str(vars(attempt)) and w.google.nonce not in str(vars(attempt))
    response = await w.finish(state)
    assert response.headers['location'] == 'https://ui.example/c/chat-123?drive=connected'
    with pytest.raises(GoogleWorkspaceConnectionError):
        await w.finish(state)
    restarted = GoogleWorkspaceConnectionService(session_factory=w.factory)
    status = await restarted.get_status('user')
    assert status['connected'] and status['account_email'] == 'verified@example.test'
    assert 'secret' not in repr(status)
    token = await restarted.get_access_token('user')
    assert token['access_token'] == 'access-secret' and 'refresh_token' not in token
    assert not (await restarted.get_status('other'))['connected']
    with pytest.raises(GoogleWorkspaceConnectionError):
        await restarted.get_access_token('other')
    async with w.factory() as db:
        row = (await db.scalars(select(OAuthSession))).one()
        assert row.provider == 'mcp:google-workspace' and row.user_id == 'user'
        assert 'refresh-secret' not in row.token and 'access-secret' not in row.token


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'change',
    [
        'subject',
        'audience',
        'nonce',
        'issuer',
        'expired',
        'broader_scope',
        'no_scope',
        'browser',
        'timeout',
        'revoke',
        'pending',
        'permission',
        'session',
        'disconnect',
    ],
)
async def test_callback_refuses_invalid_or_revoked_authorization(workspace, change):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError
    from weai.integrations.google_workspace.models import WorkspaceAttempt
    from weai.models.auths import Auth
    from weai.models.users import User

    w = workspace
    state = await w.begin()
    w.google.claims.update(
        {
            'subject': {'sub': 'wrong'},
            'audience': {'aud': 'other'},
            'nonce': {'nonce': 'other'},
            'issuer': {'iss': 'https://other.example'},
            'expired': {'exp': 1},
        }.get(change, {})
    )
    if change in ('broader_scope', 'no_scope'):
        w.google.scope = DRIVE + ' https://www.googleapis.com/auth/drive' if change == 'broader_scope' else ''
    if change == 'timeout':
        async with w.factory.begin() as db:
            await db.execute(update(WorkspaceAttempt).values(expires_at=int(time.time()) - 1))
    if change == 'pending':
        async with w.factory.begin() as db:
            await db.execute(update(User).where(User.id == 'user').values(role='pending'))
    if change == 'revoke':
        async with w.factory.begin() as db:
            await db.execute(update(Auth).where(Auth.id == 'user').values(session_stamp='changed'))
    if change == 'permission':
        w.settings['user.permissions'] = {'chat': {'file_upload': False}}
    if change == 'disconnect':
        await w.service.disconnect('user')
    kwargs = {'browser': {}} if change == 'browser' else {'bearer': ''} if change == 'session' else {}
    with pytest.raises(GoogleWorkspaceConnectionError):
        await w.finish(state, **kwargs)
    assert not (await w.service.get_status('user'))['connected']


@pytest.mark.asyncio
async def test_refresh_recovery_disconnect_and_restart(workspace):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError

    w = workspace
    await w.finish(await w.begin())
    first = await w.service.get_access_token('user')
    w.google.refresh_status = 503
    with pytest.raises(GoogleWorkspaceConnectionError) as error:
        await w.service.get_access_token('user', force_refresh=True)
    assert error.value.status_code == 503
    assert (await w.service.get_access_token('user')) == first
    w.google.refresh_status = 200
    assert (await w.service.get_access_token('user', force_refresh=True))['access_token'] == 'new-access'
    w.google.refresh_status = 400
    with pytest.raises(GoogleWorkspaceConnectionError):
        await w.service.get_access_token('user', force_refresh=True)
    assert (await w.service.get_status('user'))['state'] == 'reconnect_required'
    await w.finish(await w.begin())
    await w.service.disconnect('user')
    assert (await w.service.get_status('user'))['state'] == 'disconnected'
    with pytest.raises(GoogleWorkspaceConnectionError):
        await w.service.get_access_token('user')


@pytest.mark.asyncio
async def test_unsafe_return_and_origin_fall_back_to_application(workspace):
    state = await workspace.begin('//other.example/path', origin='https://evil.example')
    assert (await workspace.finish(state)).headers['location'] == APP + '/?drive=connected'


@pytest.mark.asyncio
async def test_absolute_frontend_return_is_limited_to_allowed_origins(workspace):
    state = await workspace.begin('https://ui.example/c/another-chat', origin='https://evil.example')
    assert (await workspace.finish(state)).headers['location'] == 'https://ui.example/c/another-chat?drive=connected'


@pytest.mark.asyncio
async def test_google_login_ignores_workspace_scopes_in_stored_config(monkeypatch):
    from authlib.integrations.starlette_client import OAuth

    import weai.config.auth_oauth as config_auth_oauth
    import weai.config.webui_chat as config_webui_chat
    import weai.models.config as config_config

    monkeypatch.setattr(
        config_config.Config,
        'get_namespace',
        AsyncMock(
            return_value={
                'oauth.google.client_id': 'client',
                'oauth.google.client_secret': 'secret',
                'oauth.google.scope': DRIVE,
            }
        ),
    )
    await config_auth_oauth.load_oauth_providers()
    client = config_auth_oauth.OAUTH_PROVIDERS['google']['register'](OAuth())
    assert set(client.client_kwargs['scope'].split()) == {'openid', 'email', 'profile'}


@pytest.mark.asyncio
async def test_official_mcp_alias_uses_shared_grant_only_for_its_destination(workspace, monkeypatch):
    from weai.integrations.google_workspace import service
    from weai.utils.oauth.client_manager import OAuthClientManager

    await workspace.finish(await workspace.begin())
    monkeypatch.setattr(service, 'get_google_workspace_service', lambda: workspace.service)
    official = {
        'type': 'mcp',
        'url': 'https://docsmcp.googleapis.com/mcp/v1',
        'info': {'id': 'my-docs'},
        'config': {'enable': True},
    }
    workspace.settings['tool_server.connections'] = [official]
    manager = OAuthClientManager(SimpleNamespace())
    assert (await manager.get_oauth_token('user', 'mcp:my-docs'))['access_token'] == 'access-secret'
    assert await manager.get_oauth_token('user', 'mcp:google-workspace') is None
    generic = {**official, 'url': 'https://other.example/mcp/v1'}
    assert await manager.get_oauth_token('user', 'mcp:my-docs', connection=generic) is None


@pytest.mark.asyncio
async def test_official_profile_uses_canonical_credentials_and_restricts_scopes(workspace):
    from weai.utils.oauth.discovery import (
        apply_connection_oauth_options,
        recover_oauth_client_metadata,
        resolve_oauth_client_info,
    )

    official = {
        'type': 'mcp',
        'url': 'https://sheetsmcp.googleapis.com/mcp/v1',
        'auth_type': 'oauth_2.1_static',
        'info': {
            'id': 'custom-id',
            'oauth_scope': 'https://www.googleapis.com/auth/drive',
            'oauth_client_id': 'old-client',
            'oauth_client_secret': 'old-secret',
        },
    }
    resolved = resolve_oauth_client_info(official)
    info = apply_connection_oauth_options(official, await recover_oauth_client_metadata(official, resolved))
    assert info['client_id'] == 'client' and info['client_secret'] == 'client-secret'
    assert set(info['scope'].split()) == {'openid', 'email', 'profile', DRIVE}
    assert info['redirect_uris'] == [APP + '/oauth/clients/mcp:google-drive/callback']


@pytest.mark.asyncio
@pytest.mark.parametrize('client_id,scope', [
    ('mcp:google-drive', ''),
    ('mcp:custom-docs', DRIVE),
    ('mcp:custom-docs', 'https://www.googleapis.com/auth/drive'),
])
async def test_retired_google_grants_cannot_be_sent_to_reconfigured_destination(workspace, monkeypatch, client_id, scope):
    from weai.utils.oauth.client_manager import OAuthClientManager
    from weai.models.oauth_sessions import OAuthSessions

    monkeypatch.setattr(OAuthSessions, 'get_session_by_provider_and_user_id', AsyncMock(return_value=SimpleNamespace(
        token={'access_token': 'retired-google-grant', 'scope': scope}, expires_at=time.time()+3600)))
    manager = OAuthClientManager(SimpleNamespace())
    assert await manager.get_oauth_token('user', client_id,
        connection={'type': 'mcp', 'url': 'https://other.example/mcp/v1'}) is None


@pytest.mark.asyncio
async def test_picker_configuration_uses_login_client_and_app_number(workspace, monkeypatch):
    from starlette.responses import Response

    app_meta = importlib.import_module('weai.routers.app_meta')
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_SECRET', raising=False)

    workspace.settings.update(
        {'google_drive.client_id': 'stale', 'google_drive.api_key': 'picker-key', 'google_drive.app_id': '1234'}
    )
    monkeypatch.setattr(app_meta.Users, 'has_users', AsyncMock(return_value=True))
    req = workspace.request('/api/config', bearer='')
    body = await app_meta.get_app_config(req, Response())
    assert body['google_drive'] == {'client_id': 'client', 'api_key': 'picker-key', 'app_id': '1234'}
    assert 'client-secret' not in repr(body)


@pytest.mark.asyncio
async def test_separate_agent_client_applies_to_picker_and_authorization(workspace, monkeypatch):
    from starlette.responses import Response

    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError

    app_meta = importlib.import_module('weai.routers.app_meta')
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_SECRET', raising=False)
    monkeypatch.setattr(app_meta.Users, 'has_users', AsyncMock(return_value=True))
    monkeypatch.setenv('GOOGLE_WORKSPACE_CLIENT_ID', 'agent-client')
    with pytest.raises(GoogleWorkspaceConnectionError) as exc:
        await workspace.begin()
    assert exc.value.status_code == 503
    monkeypatch.setenv('GOOGLE_WORKSPACE_CLIENT_SECRET', 'agent-client-secret')
    request = workspace.request('/drive/connect')
    response = await workspace.service.begin_authorization(request, SimpleNamespace(id='user'), '/')
    assert parse_qs(urlsplit(response.headers['location']).query)['client_id'] == ['agent-client']
    body = await app_meta.get_app_config(workspace.request('/api/config', bearer=''), Response())
    assert body['google_drive']['client_id'] == 'agent-client'
    assert 'agent-client-secret' not in repr(body)


@pytest.mark.asyncio
async def test_mcp_authorization_alias_validates_configured_grants(workspace, monkeypatch):
    from starlette.responses import Response

    from weai import env
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError, service

    oauth_callbacks = importlib.import_module('weai.routers.oauth_callbacks')
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_WORKSPACE_CLIENT_SECRET', raising=False)

    monkeypatch.setattr(service, 'get_google_workspace_service', lambda: workspace.service)
    monkeypatch.setattr(oauth_callbacks, 'ENABLE_TOOL_SERVERS', True)
    monkeypatch.setattr(env, 'ENABLE_TOOL_SERVERS', True)
    alias = 'mcp:google-sheets'
    official = {
        'type': 'mcp',
        'url': 'https://sheetsmcp.googleapis.com/mcp/v1',
        'info': {'id': 'google-sheets'},
        'auth_type': 'oauth_2.1_static',
        'config': {'enable': True, 'access_grants': []},
    }
    workspace.settings['tool_server.connections'] = [official]
    request = workspace.request(f'/oauth/clients/{alias}/authorize', {'return_to': '/c/my-chat'})
    request.scope['path_params'] = {'client_id': alias}
    user = SimpleNamespace(id='user', role='user')
    with pytest.raises(GoogleWorkspaceConnectionError) as exc:
        await oauth_callbacks.oauth_client_authorize(alias, request, Response(), user=user)
    assert exc.value.status_code == 403
    official['config']['access_grants'] = [{'principal_type': 'user', 'principal_id': 'user', 'permission': 'read'}]
    response = await oauth_callbacks.oauth_client_authorize(alias, request, Response(), user=user)
    params = parse_qs(urlsplit(response.headers['location']).query)
    assert params['redirect_uri'] == [APP + '/oauth/clients/mcp:google-drive/callback']
    workspace.google.nonce, workspace.google.challenge = params['nonce'][0], params['code_challenge'][0]
    callback = workspace.request(
        '/oauth/clients/mcp:google-drive/callback', {'state': params['state'][0], 'code': 'code'}
    )
    result = await oauth_callbacks.oauth_client_callback('mcp:google-drive', callback, Response())
    assert result.headers['location'] == 'https://ui.example/c/my-chat?drive=connected'


@pytest.mark.asyncio
async def test_legacy_grants_require_new_consent(workspace):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError
    from weai.models.oauth_sessions import OAuthSession

    async with workspace.factory.begin() as db:
        await db.execute(
            text(
                'CREATE TABLE ar_drive_credential (user_id TEXT PRIMARY KEY, '
                'encrypted_refresh_token BLOB, created_at DATETIME)'
            )
        )
        await db.execute(
            text('INSERT INTO ar_drive_credential VALUES (:id, :legacy, CURRENT_TIMESTAMP)'),
            {'id': 'user', 'legacy': b'old'},
        )
    assert (await workspace.service.get_status('user'))['state'] == 'disconnected'
    async with workspace.factory.begin() as db:
        db.add(
            OAuthSession(
                id='old',
                user_id='user',
                provider='mcp:google-drive',
                token='legacy',
                created_at=1,
                updated_at=1,
                expires_at=1,
            )
        )
    assert (await workspace.service.get_status('user'))['state'] == 'reconnect_required'
    with pytest.raises(GoogleWorkspaceConnectionError):
        await workspace.service.get_access_token('user')


@pytest.mark.asyncio
async def test_generic_oauth_session_readers_cannot_disclose_workspace_secrets(workspace, monkeypatch):
    from weai.integrations.google_workspace import service
    from weai.models.oauth_sessions import OAuthSessions

    monkeypatch.setattr(service, 'get_google_workspace_service', lambda: workspace.service)
    await workspace.finish(await workspace.begin())
    rows = await OAuthSessions.get_sessions_by_user_id('user')
    row = next(row for row in rows if row.provider == 'mcp:google-workspace')
    by_id = await OAuthSessions.get_session_by_id(row.id)
    scoped = await OAuthSessions.get_session_by_id_and_user_id(row.id, 'user')
    by_provider = await OAuthSessions.get_session_by_provider_and_user_id(row.provider, 'user')
    assert all(item.token == {} for item in (row, by_id, scoped, by_provider))
    assert await OAuthSessions.delete_sessions_by_user_id_and_provider('user', row.provider)
    assert (await workspace.service.get_status('user'))['state'] == 'disconnected'


@pytest.mark.asyncio
@pytest.mark.parametrize('workspace', ['postgres'], indirect=True)
async def test_concurrent_postgres_refresh_and_disconnect(workspace):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError, GoogleWorkspaceConnectionService
    from weai.models.oauth_sessions import OAuthSession

    w = workspace
    await w.finish(await w.begin())
    async with w.factory.begin() as db:
        await db.execute(update(OAuthSession).values(expires_at=1))
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        return w.google.dispatch(request)

    first_worker = GoogleWorkspaceConnectionService(w.factory, httpx.MockTransport(delayed))
    refresh = asyncio.create_task(first_worker.get_access_token('user'))
    await asyncio.wait_for(entered.wait(), 5)
    second = asyncio.create_task(w.service.get_access_token('user'))
    release.set()
    pair = await asyncio.gather(refresh, second)
    assert [token['access_token'] for token in pair] == ['new-access', 'new-access']
    assert w.google.refresh_calls == 1
    entered.clear()
    release.clear()
    refresh = asyncio.create_task(first_worker.get_access_token('user', force_refresh=True))
    await asyncio.wait_for(entered.wait(), 5)
    revoke = asyncio.create_task(w.service.disconnect('user'))
    release.set()
    await asyncio.gather(refresh, revoke)
    with pytest.raises(GoogleWorkspaceConnectionError):
        await first_worker.get_access_token('user')


@pytest.mark.asyncio
async def test_refresh_uses_one_database_connection(workspace, monkeypatch):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionService
    from weai.internal import db as weai_db

    w = workspace
    await w.finish(await w.begin())
    async with w.engine.begin() as db:
        await db.run_sync(_Config.__table__.create)
    engine = create_async_engine(w.engine.url, pool_size=1, max_overflow=0, pool_timeout=0.1)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(weai_db, 'AsyncSessionLocal', factory)
    monkeypatch.setattr(_Config, 'get_many', staticmethod(_real_get_many))
    monkeypatch.setattr(_Config, 'DEFAULTS', w.settings)
    monkeypatch.setattr(_Config, 'PERSISTENT_ENABLED', True)
    monkeypatch.setattr(_Config, 'OAUTH_PERSISTENT_ENABLED', True)
    service = GoogleWorkspaceConnectionService(factory, httpx.MockTransport(w.google.dispatch))
    try:
        assert (await service.get_access_token('user', force_refresh=True))['access_token'] == 'new-access'
        assert w.google.refresh_calls == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_client_change_immediately_requires_reconnect(workspace, monkeypatch):
    from weai.integrations.google_workspace import GoogleWorkspaceConnectionError

    await workspace.finish(await workspace.begin())
    monkeypatch.setenv('GOOGLE_WORKSPACE_CLIENT_ID', 'different-client')
    monkeypatch.setenv('GOOGLE_WORKSPACE_CLIENT_SECRET', 'different-secret')
    assert (await workspace.service.get_status('user'))['state'] == 'reconnect_required'
    with pytest.raises(GoogleWorkspaceConnectionError):
        await workspace.service.get_access_token('user')


@pytest.mark.asyncio
async def test_current_role_overrides_captured_admin_at_invocation(workspace, monkeypatch):
    from weai.utils.tools import mcp_loader as tools
    from weai.integrations import google_workspace
    from fastapi import HTTPException

    await workspace.finish(await workspace.begin())
    monkeypatch.setattr(google_workspace, 'get_google_workspace_service', lambda: workspace.service)
    connection = {'type': 'mcp', 'url': 'https://drivemcp.googleapis.com/mcp/v1',
                  'config': {'enable': True, 'access_grants': []}}
    with pytest.raises(HTTPException) as error:
        await tools.build_tool_server_headers(connection, SimpleNamespace(), SimpleNamespace(id='user', role='admin'))
    assert error.value.status_code == 403
