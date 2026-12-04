"""Per-user authorization, durable credentials, and serialized Google token refresh."""

import base64
import hashlib
import logging
import os
import re
import secrets
import time
import uuid
from functools import lru_cache
from urllib.parse import urlencode, urlsplit

from cryptography.fernet import InvalidToken
from sqlalchemy import delete, exists, select
from starlette.responses import RedirectResponse

from weai.internal.db import AsyncSessionLocal
from weai.models.auths import Auth
from weai.models.config import Config
from weai.models.oauth_sessions import OAuthSession, OAuthSessions
from weai.models.users import User

from .errors import GoogleWorkspaceConnectionError as ConnectionError
from .models import WorkspaceAttempt, WorkspaceConnection
from .provider import AUTHORIZATION_URL, Google, validated_scopes
from .registry import (
    CALLBACK_PATH,
    CLI_SERVICE_NAMES,
    GOOGLE_WORKSPACE_TOOL_IDS,
    PROVIDER,
    SCOPE_PROFILE_DRIVE_FILE,
    active_scope_profile,
    cli_name_from_client_id,
    configured_cli_service,
    configured_official_connection,
    granted_scopes_cover_cli,
    requested_scope_string,
)

log = logging.getLogger(__name__)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _origin(url):
    try:
        parsed = urlsplit(str(url or ''))
        if parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password:
            return f'{parsed.scheme}://{parsed.netloc}'
    except ValueError:
        pass
    return ''


def _return_url(request, settings, return_to):
    from weai.config.webui_chat import CORS_ALLOW_ORIGIN

    base = _origin(settings.get('weai.url')) or _origin(settings.get('oauth.google.redirect_uri'))
    allowed = {origin for url in [base, *CORS_ALLOW_ORIGIN] if (origin := _origin(url))}
    referer = request.headers.get('referer') or ''
    frontend_origin = next(
        (origin for header in ('origin', 'referer') if (origin := _origin(request.headers.get(header))) in allowed),
        base,
    )
    path = return_to
    if _origin(return_to) in allowed:
        frontend_origin = _origin(return_to)
        path = urlsplit(return_to).path
    elif path is None and _origin(referer) in allowed:
        path = urlsplit(referer).path
    if not isinstance(path, str) or not re.fullmatch(r'/(?:c/[\w-]+|workspace/documents(?:/[\w-]+)?/?)?', path):
        path = '/'
    return f'{frontend_origin}{path}?drive=connected'


async def google_client_settings(*, db=None):
    values = await Config.get_many(
        'oauth.google.client_id', 'oauth.google.client_secret', 'oauth.google.redirect_uri', 'weai.url', db=db
    )
    # The dedicated agent client is environment-owned, so a stored empty default cannot mask deployment changes.
    workspace_id = os.getenv('GOOGLE_WORKSPACE_CLIENT_ID')
    workspace_secret = os.getenv('GOOGLE_WORKSPACE_CLIENT_SECRET')
    if workspace_id or workspace_secret:
        if not workspace_id or not workspace_secret:
            raise ConnectionError('not_configured', 'Configure both Google Workspace client credentials.', 503)
        return values, workspace_id, workspace_secret
    # Workers start without the HTTP app's config registration and its migration/static-file side effects.
    if (
        not Config.DEFAULTS
        and os.getenv('ENABLE_PERSISTENT_CONFIG', 'True').lower() == 'true'
        and os.getenv('ENABLE_OAUTH_PERSISTENT_CONFIG', 'False').lower() == 'true'
    ):
        values.update(await _stored_login_values(db))
    client_id = values.get('oauth.google.client_id', os.getenv('GOOGLE_CLIENT_ID'))
    secret = values.get('oauth.google.client_secret', os.getenv('GOOGLE_CLIENT_SECRET'))
    if not client_id or not secret:
        raise ConnectionError('not_configured', 'Google Workspace authorization is not configured.', 503)
    return values, client_id, secret


async def _stored_login_values(db):
    if db is None:
        async with AsyncSessionLocal() as session:
            return await _stored_login_values(session)
    rows = await db.execute(select(Config.key, Config.value).where(Config.key.in_(
        ['oauth.google.client_id', 'oauth.google.client_secret', 'oauth.google.redirect_uri']
    )))
    return dict(rows.all())


def _subject(user):
    identity = (user.oauth or {}).get('google') if user and isinstance(user.oauth, dict) else None
    return identity.get('sub') if isinstance(identity, dict) and isinstance(identity.get('sub'), str) else None


async def _browser_session(request, user_id):
    from weai.utils.auth import decode_token, get_http_authorization_cred, is_valid_token

    auth = get_http_authorization_cred(request.headers.get('authorization'))
    raw = auth.credentials if auth else request.cookies.get('token', '')
    claims = decode_token(raw) if raw else None
    invalid = ConnectionError('session_invalid', 'Sign in again to connect Google Workspace.', 401)
    if not claims or claims.get('id') != user_id or claims.get('typ', 'session') != 'session':
        raise invalid
    from fastapi import HTTPException

    try:
        valid = await is_valid_token(claims, getattr(request.app.state, 'redis', None))
    except HTTPException as exc:
        if exc.status_code in (401, 403):
            raise invalid from None
        raise
    if not valid:
        raise invalid
    return _hash(raw), claims.get('session_stamp')


async def _permission(user, client_id):
    from weai.utils.access_control import has_connection_access, has_permission

    if client_id:
        from weai.models.groups import Groups

        group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
        if cli_name_from_client_id(client_id):
            cli_connection = await configured_cli_service(client_id)
            if (
                cli_connection
                and (cli_connection.get('config') or {}).get('enable')
                and await has_connection_access(user, cli_connection, user_group_ids=group_ids)
            ):
                return
            raise ConnectionError('forbidden', 'You do not have access to this Google Workspace integration.', 403)

        from weai.env import ENABLE_TOOL_SERVERS

        connection = await configured_official_connection(client_id)
        if (
            ENABLE_TOOL_SERVERS
            and connection
            and (connection.get('config') or {}).get('enable')
            and await has_connection_access(user, connection, user_group_ids=group_ids)
        ):
            return
    else:
        if await Config.get('google_drive.enable', False):
            if user.role == 'admin' or await has_permission(
                user.id, 'chat.file_upload', await Config.get('user.permissions')
            ):
                return
        if await Config.get('google_workspace.cli.enable', False):
            from weai.models.groups import Groups

            group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
            for cli in CLI_SERVICE_NAMES:
                cli_connection = await configured_cli_service(cli)
                if cli_connection and await has_connection_access(user, cli_connection, user_group_ids=group_ids):
                    return
    raise ConnectionError('forbidden', 'You do not have access to this Google Workspace integration.', 403)


def _invalidate(conn, state):
    conn.state = state
    conn.session_id = conn.subject = conn.account_email = None
    conn.scopes = []
    conn.generation += 1


class GoogleWorkspaceConnectionService:
    def __init__(self, session_factory=None, transport=None):
        self.sessions = session_factory or AsyncSessionLocal
        self.google = Google(transport)

    async def _principal(self, db, user_id, *, lock=False):
        stmt = select(User, Auth).join(Auth, Auth.id == User.id).where(User.id == user_id)
        if lock:
            stmt = stmt.with_for_update()
        row = (await db.execute(stmt)).one_or_none()
        if row is None or not row.Auth.active or row.User.role not in ('admin', 'user'):
            raise ConnectionError('forbidden', 'Google Workspace requires an approved WeAI account.', 403)
        if not _subject(row.User):
            raise ConnectionError(
                'google_identity_required', 'Link your Google identity before connecting Workspace.', 403
            )
        return row.User, row.Auth

    async def _connection(self, db, user_id):
        # The user's locked identity row serializes creation as well as update across processes.
        conn = await db.get(WorkspaceConnection, user_id)
        if conn is None:
            conn = WorkspaceConnection(
                user_id=user_id, connection_id=str(uuid.uuid4()), state='disconnected', generation=0, scopes=[]
            )
            db.add(conn)
            await db.flush()
        return conn

    async def _state(self, db, user_id, user, conn, *, profile: str | None = None):
        if conn is None:
            legacy = select(OAuthSession.id).where(
                OAuthSession.user_id == user_id,
                OAuthSession.provider.in_(
                    [PROVIDER, *('mcp:' + alias for alias in GOOGLE_WORKSPACE_TOOL_IDS.values())]
                ),
            )
            if await db.scalar(select(exists(legacy))):
                return 'reconnect_required'
            return 'disconnected'
        if conn.state == 'connected':
            if not conn.session_id or _subject(user) != conn.subject:
                return 'reconnect_required'
            effective_profile = profile or await active_scope_profile(db=db)
            try:
                validated_scopes(' '.join(conn.scopes or []), profile=effective_profile)
            except (ConnectionError, TypeError):
                return 'reconnect_required'
            stored = await db.get(OAuthSession, conn.session_id)
            try:
                _, client_id, _ = await google_client_settings(db=db)
                if not stored or OAuthSessions._decrypt_token(stored.token)['client_id'] != client_id:
                    return 'reconnect_required'
            except (InvalidToken, KeyError, TypeError, ValueError):
                return 'reconnect_required'
        return conn.state

    async def get_status(self, user_id: str) -> dict:
        async with self.sessions() as db:
            conn = await db.get(WorkspaceConnection, user_id)
            profile = await active_scope_profile(db=db)
            try:
                user, _ = await self._principal(db, user_id)
                state = await self._state(db, user_id, user, conn, profile=profile)
            except ConnectionError as exc:
                state = exc.code
            connected = state == 'connected'
            scopes = conn.scopes if connected else []
            cli_services = {
                cli: connected and granted_scopes_cover_cli(scopes, cli, profile=profile)
                for cli in CLI_SERVICE_NAMES
            }
            drive_cid = (os.getenv('GOOGLE_DRIVE_CLIENT_ID') or '').strip()
            workspace_cid = (os.getenv('GOOGLE_WORKSPACE_CLIENT_ID') or '').strip()
            config_warning = None
            if profile == SCOPE_PROFILE_DRIVE_FILE and drive_cid and workspace_cid and drive_cid != workspace_cid:
                config_warning = (
                    'GOOGLE_DRIVE_CLIENT_ID differs from GOOGLE_WORKSPACE_CLIENT_ID under drive_file scope; '
                    'Picker grants may fail with permission denied until unified or switched to full scope.'
                )
                log.warning(config_warning)
            return {
                'connected': connected,
                'state': state,
                'account_email': conn.account_email if connected else None,
                'scopes': scopes,
                'scope_profile': profile,
                'services': list(GOOGLE_WORKSPACE_TOOL_IDS),
                'cli_services': cli_services,
                'config_warning': config_warning,
                'reason': None if connected else state,
            }

    async def begin_authorization(self, request, user, return_to=None):
        session_hash, stamp = await _browser_session(request, user.id)
        settings, client_id, _ = await google_client_settings()
        callback_origin = _origin(settings.get('oauth.google.redirect_uri')) or _origin(settings.get('weai.url'))
        redirect_uri = (callback_origin or _origin(request.base_url)) + CALLBACK_PATH
        alias = (request.scope.get('path_params') or {}).get('client_id')
        state = 'gw1.' + secrets.token_urlsafe(32)
        verifier, nonce = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
        browser = request.session.setdefault('workspace_browser', secrets.token_urlsafe(32))
        now = int(time.time())
        async with self.sessions() as permission_db:
            authorized_principal, _ = await self._principal(permission_db, user.id)
        await _permission(authorized_principal, alias)
        profile = await active_scope_profile()
        async with self.sessions.begin() as db:
            principal, auth = await self._principal(db, user.id, lock=True)
            if stamp != auth.session_stamp:
                raise ConnectionError('session_invalid', 'Sign in again to connect Google Workspace.', 401)
            if principal.role != authorized_principal.role:
                raise ConnectionError('authorization_changed', 'Start a new Google Workspace connection.', 409)
            conn = await self._connection(db, user.id)
            await db.execute(delete(WorkspaceAttempt).where(WorkspaceAttempt.expires_at <= now))
            context = {
                'verifier': verifier,
                'nonce': nonce,
                'redirect_uri': redirect_uri,
                'client_id': client_id,
                'subject': _subject(principal),
                'alias': alias,
                'scope_profile': profile,
                'return_url': _return_url(request, settings, return_to),
            }
            db.add(
                WorkspaceAttempt(
                    state_hash=_hash(state),
                    user_id=user.id,
                    browser_hash=_hash(browser),
                    session_hash=session_hash,
                    expires_at=now + 600,
                    generation=conn.generation,
                    context=OAuthSessions._encrypt_token(context),
                )
            )
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        return RedirectResponse(
            AUTHORIZATION_URL
            + '?'
            + urlencode(
                {
                    'client_id': client_id,
                    'redirect_uri': redirect_uri,
                    'response_type': 'code',
                    'scope': requested_scope_string(profile),
                    'access_type': 'offline',
                    'prompt': 'consent',
                    'include_granted_scopes': 'false',
                    'state': state,
                    'nonce': nonce,
                    'code_challenge_method': 'S256',
                    'code_challenge': challenge,
                }
            ),
            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
        )

    async def complete_authorization(self, request):
        state = request.query_params.get('state') or ''
        browser = request.session.get('workspace_browser') or ''
        if not state.startswith('gw1.') or len(state) > 128 or not browser:
            raise ConnectionError('invalid_state', 'This Google connection request is invalid or expired.', 400)
        # Consume in a separate committed transaction before crossing the provider boundary.
        async with self.sessions.begin() as db:
            attempt = (
                (
                    await db.execute(
                        delete(WorkspaceAttempt)
                        .where(
                            WorkspaceAttempt.state_hash == _hash(state),
                            WorkspaceAttempt.browser_hash == _hash(browser),
                            WorkspaceAttempt.expires_at > int(time.time()),
                        )
                        .returning(*WorkspaceAttempt.__table__.c)
                    )
                )
                .mappings()
                .one_or_none()
            )
        if attempt is None:
            raise ConnectionError('invalid_state', 'This Google connection request is invalid or expired.', 400)
        user_id = attempt['user_id']
        session_hash, stamp = await _browser_session(request, user_id)
        if not secrets.compare_digest(session_hash, attempt['session_hash']):
            raise ConnectionError('session_invalid', 'Use the same WeAI session that started this connection.', 403)
        code = request.query_params.get('code')
        if not code or request.query_params.get('error'):
            raise ConnectionError('authorization_denied', 'Google Workspace access was not granted.', 400)
        context = OAuthSessions._decrypt_token(attempt['context'])
        _, client_id, secret = await google_client_settings()
        if client_id != context['client_id']:
            raise ConnectionError('client_changed', 'Google configuration changed. Start a new connection.', 409)
        # Resolve connection/group policy before acquiring the credential lock;
        # permission helpers may use their own database session.
        async with self.sessions() as permission_db:
            authorized_principal, _ = await self._principal(permission_db, user_id)
        await _permission(authorized_principal, context['alias'])
        async with self.sessions.begin() as db:
            principal, auth = await self._principal(db, user_id, lock=True)
            conn = await self._connection(db, user_id)
            if (
                auth.session_stamp != stamp
                or principal.role != authorized_principal.role
                or _subject(principal) != context['subject']
                or conn.generation != attempt['generation']
                or attempt['expires_at'] <= time.time()
            ):
                raise ConnectionError('authorization_changed', 'Start a new Google Workspace connection.', 409)
            token = await self.google.token(
                client_id,
                secret,
                code=code,
                grant_type='authorization_code',
                code_verifier=context['verifier'],
                redirect_uri=context['redirect_uri'],
            )
            current_profile = await active_scope_profile(db=db)
            attempt_profile = context.get('scope_profile') or current_profile
            if attempt_profile != current_profile:
                raise ConnectionError('authorization_changed', 'Start a new Google Workspace connection.', 409)
            scopes = validated_scopes(token.get('scope'), profile=current_profile)
            identity = await self.google.verified_identity(token, client_id, context['nonce'])
            if identity['sub'] != _subject(principal):
                raise ConnectionError('account_mismatch', 'Choose the Google account linked to your WeAI account.', 403)
            if not isinstance(token.get('refresh_token'), str) or not token['refresh_token']:
                raise ConnectionError(
                    'offline_access_required', 'Google must grant offline access. Reconnect Google Workspace.', 400
                )
            now = int(time.time())
            # Replace any unverified canonical row. Only a verified binding makes a token usable.
            conn.session_id = None
            await db.flush()
            await db.execute(delete(OAuthSession).filter_by(user_id=user_id, provider=PROVIDER))
            stored = OAuthSession(
                id=str(uuid.uuid4()),
                user_id=user_id,
                provider=PROVIDER,
                token=OAuthSessions._encrypt_token(
                    {
                        'access_token': token['access_token'],
                        'refresh_token': token['refresh_token'],
                        'client_id': client_id,
                    }
                ),
                expires_at=token['expires_at'],
                created_at=now,
                updated_at=now,
            )
            db.add(stored)
            await db.flush()
            conn.session_id, conn.state, conn.subject = stored.id, 'connected', identity['sub']
            conn.account_email, conn.scopes = identity['email'], scopes
            conn.generation += 1
        return RedirectResponse(
            context['return_url'], headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
        )

    async def get_access_token(self, user_id: str, *, force_refresh=False) -> dict:
        failure = None
        async with self.sessions.begin() as db:
            profile = await active_scope_profile(db=db)
            user, _ = await self._principal(db, user_id, lock=True)
            conn = await db.get(WorkspaceConnection, user_id)
            state = await self._state(db, user_id, user, conn, profile=profile)
            if state != 'connected':
                raise ConnectionError(state, 'Connect your Google Workspace account.', 401)
            stored = await db.scalar(
                select(OAuthSession).filter_by(id=conn.session_id, user_id=user_id, provider=PROVIDER).with_for_update()
            )
            if stored is None:
                raise ConnectionError('reconnect_required', 'Reconnect your Google Workspace account.', 401)
            try:
                token = OAuthSessions._decrypt_token(stored.token)
                if force_refresh or stored.expires_at <= time.time() + 60:
                    _, client_id, secret = await google_client_settings(db=db)
                    if token['client_id'] != client_id:
                        raise ConnectionError(
                            'client_changed', 'Reconnect after the Google client configuration change.', 401
                        )
                    refreshed = await self.google.token(
                        client_id, secret, grant_type='refresh_token', refresh_token=token['refresh_token']
                    )
                    if 'scope' in refreshed:
                        conn.scopes = validated_scopes(refreshed['scope'], profile=profile)
                    token['access_token'] = refreshed['access_token']
                    if refreshed.get('refresh_token'):
                        token['refresh_token'] = refreshed['refresh_token']
                    stored.token = OAuthSessions._encrypt_token(token)
                    stored.expires_at, stored.updated_at = refreshed['expires_at'], int(time.time())
                return {
                    'access_token': token['access_token'],
                    'expires_at': stored.expires_at,
                    'account_email': conn.account_email,
                    'scopes': conn.scopes,
                    'connection_id': conn.connection_id,
                    'generation': conn.generation,
                }
            except ConnectionError as exc:
                if exc.code not in ('invalid_grant', 'scope_mismatch', 'client_changed'):
                    raise
                failure = exc
            except (InvalidToken, KeyError, TypeError, ValueError):
                failure = ConnectionError('reconnect_required', 'Reconnect your Google Workspace account.', 401)
            _invalidate(conn, 'reconnect_required')
            await db.flush()
            await db.delete(stored)
        raise failure

    async def disconnect(self, user_id: str):
        async with self.sessions.begin() as db:
            if not await db.scalar(select(User.id).where(User.id == user_id).with_for_update()):
                return
            conn = await self._connection(db, user_id)
            _invalidate(conn, 'disconnected')
            await db.flush()
            await db.execute(delete(OAuthSession).filter_by(user_id=user_id, provider=PROVIDER))
            await db.execute(delete(WorkspaceAttempt).filter_by(user_id=user_id))


@lru_cache(maxsize=1)
def get_google_workspace_service():
    return GoogleWorkspaceConnectionService()
