from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import urllib
import uuid
from datetime import datetime, timedelta

import aiohttp
import jwt
from authlib.integrations.starlette_client import OAuth
from authlib.oidc.core import UserInfo
from fastapi import HTTPException, status
from joserfc.errors import BadSignatureError
from starlette.responses import RedirectResponse

from weai.config.auth_oauth import OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID, OAUTH_AUTHORIZE_PARAMS, OAUTH_PROVIDERS, load_oauth_providers
from weai.config.webui_chat import OAUTH_CLIENT_TIMEOUT
from weai.constants import ERROR_MESSAGES
from weai.env import (
    AIOHTTP_CLIENT_SESSION_SSL,
    ENABLE_OAUTH_EMAIL_FALLBACK,
    ENABLE_OAUTH_ID_TOKEN_COOKIE,
    OAUTH_MAX_SESSIONS_PER_USER,
    REDIS_KEY_PREFIX,
    WEAI_AUTH_COOKIE_SAME_SITE,
    WEAI_AUTH_COOKIE_SECURE,
)
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.integrations.google_workspace.registry import IDENTITY_SCOPES
from weai.models.auths import Auths
from weai.models.config import Config
from weai.models.oauth_sessions import OAuthSessions
from weai.models.users import Users
from weai.utils.auth import get_password_hash, get_verified_user_by_id, revoke_user_tokens
from weai.utils.groups import apply_default_group_assignment
from weai.utils.json_codec import JSONCodec
from weai.utils.text_utils import parse_duration
from weai.utils.oauth.crypto import (
    _build_oauth_callback_error_message,
    _normalize_token_expiry,
    _remember_frontend_origin,
    _resolve_frontend_redirect_base,
)
from weai.utils.oauth.discovery import _build_well_known_urls  # noqa: F401
from weai.utils.oauth.sso_provisioning import (
    OAuthSSOProvisioningMixin,
    _get_claim,
    _parse_blocked_groups,
    get_oauth_runtime_config,
    is_in_blocked_groups,
)
from weai.utils.validate import validate_image_url

log = logging.getLogger(__name__)


async def get_system_oauth_token(request, user):
    """Get the system OAuth token for a user.

    Primary path: use the oauth_session_id cookie (browser requests).
    Fallback: look up the user's most recent OAuth session from the DB
    (covers automations, API calls, and other cookie-less contexts).
    """
    oauth_token = None
    try:
        oauth_session_id = request.cookies.get('oauth_session_id', None)
        if oauth_session_id:
            oauth_token = await request.app.state.oauth_manager.get_oauth_token(
                user.id,
                oauth_session_id,
            )

        # Fallback: no cookie (automation, API key, etc.) — use most recent session
        if oauth_token is None:
            sessions = await OAuthSessions.get_sessions_by_user_id(user.id)
            # Filter out MCP-provider sessions — their token refresh is handled
            # separately by oauth_client_manager.  Passing them to the SSO
            # oauth_manager causes a failed refresh and session deletion (#24618).
            sessions = [s for s in sessions if not (s.provider or '').startswith('mcp:')]
            if sessions:
                best = max(sessions, key=lambda s: s.updated_at)
                oauth_token = await request.app.state.oauth_manager.get_oauth_token(
                    user.id,
                    best.id,
                )
    except Exception as e:
        log.error(f'Error getting OAuth token: {e}')
    return oauth_token


class OAuthManager(OAuthSSOProvisioningMixin):
    def __init__(self, app):
        self.oauth = OAuth()
        self.app = app

        self._clients = {}
        self._refresh_locks: dict[str, asyncio.Lock] = {}

    async def initialize(self):
        # Provider connections are fixed for this worker's lifetime.
        await load_oauth_providers()

        for name, provider_config in list(OAUTH_PROVIDERS.items()):
            if 'register' not in provider_config:
                log.error(f'OAuth provider {name} missing register function')
                continue

            try:
                client = provider_config['register'](self.oauth)
            except (ValueError, TypeError) as e:
                log.error('Error registering OAuth provider %s: %s', name, e)
                OAUTH_PROVIDERS.pop(name)
                continue
            self._clients[name] = client

    def get_client(self, provider_name):
        if provider_name not in self._clients:
            self._clients[provider_name] = self.oauth.create_client(provider_name)
        return self._clients[provider_name]

    def get_server_metadata_url(self, provider_name):
        if provider_name in self._clients:
            client = self._clients[provider_name]
            return client._server_metadata_url if hasattr(client, '_server_metadata_url') else None
        return None

    async def get_oauth_token(self, user_id: str, session_id: str, force_refresh: bool = False):
        """
        Get a valid OAuth token for the user, automatically refreshing if needed.

        Args:
            user_id: The user ID
            provider: Optional provider name. If None, gets the most recent session.
            force_refresh: Force token refresh even if current token appears valid

        Returns:
            dict: OAuth token data with access_token, or None if no valid token available
        """
        try:
            # Get the OAuth session
            session = await OAuthSessions.get_session_by_id_and_user_id(session_id, user_id)
            if not session:
                log.warning(f'No OAuth session found for user {user_id}, session {session_id}')
                return None

            # Guard: MCP-provider sessions must be refreshed by
            # oauth_client_manager, not the SSO OAuthManager.  If one
            # reaches here (e.g. via a stale cookie), bail out early
            # instead of attempting a refresh that will fail and delete
            # the session (#24618).
            if (session.provider or '').startswith('mcp:'):
                log.debug(
                    'Skipping MCP session %s (provider=%s) in SSO OAuthManager — handled by oauth_client_manager',
                    session.id,
                    session.provider,
                )
                return None

            # SSO integrations may consume the ID token as well as the access token.
            expires_at = session.expires_at
            id_token = session.token.get('id_token')
            if id_token and expires_at is not None:
                try:
                    exp = jwt.decode(id_token, options={'verify_signature': False}).get('exp')
                    if exp is not None:
                        expires_at = min(expires_at, int(exp))
                except Exception as e:
                    log.debug('Could not read exp from id_token: %s', e)

            if (
                force_refresh
                or expires_at is None
                or datetime.now() + timedelta(minutes=5) >= datetime.fromtimestamp(expires_at)
            ):
                log.debug('Token refresh needed for user %s, provider %s', user_id, session.provider)
                refreshed_token = await self._refresh_token(session)
                if refreshed_token:
                    return refreshed_token
                else:
                    log.warning(
                        f'Token refresh failed for user {user_id}, provider {session.provider}, deleting session {session.id}'
                    )
                    await OAuthSessions.delete_session_by_id(session.id)

                    return None
            return session.token

        except Exception as e:
            log.error(f'Error getting OAuth token for user {user_id}: {e}')
            return None

    async def _refresh_token(self, session) -> dict:
        """
        Refresh an OAuth token if needed, with concurrency protection.

        Args:
            session: The OAuth session object

        Returns:
            dict: Refreshed token data, or None if refresh failed
        """
        redis = self.app.state.redis
        if redis:
            # Shared across workers and replicas
            refresh_lock = redis.lock(f'{REDIS_KEY_PREFIX}:oauth:refresh_lock:{session.id}', timeout=60)
        else:
            refresh_lock = self._refresh_locks.setdefault(session.id, asyncio.Lock())

        async with refresh_lock:
            # Another request may have refreshed while we waited; its refresh token is now spent
            current_session = await OAuthSessions.get_session_by_id(session.id)
            if current_session and current_session.token != session.token:
                return current_session.token

            try:
                # Perform the actual refresh
                refreshed_token = await self._perform_token_refresh(session)

                if refreshed_token:
                    # Update the session with new token data
                    session = await OAuthSessions.update_session_by_id(session.id, refreshed_token)
                    log.info('Successfully refreshed token for session %s', session.id)
                    return session.token
                else:
                    log.error(f'Failed to refresh token for session {session.id}')
                    return None

            except Exception as e:
                log.error(f'Error refreshing token for session {session.id}: {e}')
                return None

    async def _perform_token_refresh(self, session) -> dict:
        """
        Perform the actual OAuth token refresh.

        Args:
            session: The OAuth session object

        Returns:
            dict: New token data, or None if refresh failed
        """
        provider = session.provider
        token_data = session.token
        auth_config = await get_oauth_runtime_config()

        if not token_data.get('refresh_token'):
            log.warning(f'No refresh token available for session {session.id}')
            return None

        try:
            client = self.get_client(provider)
            if not client:
                log.error(f'No OAuth client found for provider {provider}')
                return None

            server_metadata_url = self.get_server_metadata_url(provider)
            token_endpoint = None
            async with aiohttp.ClientSession(trust_env=True) as session_http:
                async with session_http.get(server_metadata_url) as r:
                    if r.status == 200:
                        openid_data = await r.json()
                        token_endpoint = openid_data.get('token_endpoint')
                    else:
                        log.error(f'Failed to fetch OpenID configuration for provider {provider}')
            if not token_endpoint:
                log.error(f'No token endpoint found for provider {provider}')
                return None

            # Prepare refresh request
            refresh_data = {
                'grant_type': 'refresh_token',
                'refresh_token': token_data['refresh_token'],
                'client_id': client.client_id,
            }
            client_auth = None
            # Add client_secret if available (some providers require it)
            if hasattr(client, 'client_secret') and client.client_secret:
                if client.client_kwargs.get('token_endpoint_auth_method') == 'client_secret_basic':
                    client_auth = aiohttp.BasicAuth(client.client_id, client.client_secret)
                    if not OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID:
                        del refresh_data['client_id']
                else:
                    refresh_data['client_secret'] = client.client_secret

            # Add scope if available in client kwargs (some providers require it on refresh)
            if (
                hasattr(client, 'client_kwargs')
                and client.client_kwargs.get('scope')
                and auth_config.OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE
            ):
                refresh_data['scope'] = client.client_kwargs['scope']

            # Make refresh request
            async with aiohttp.ClientSession(trust_env=True) as session_http:
                async with session_http.post(
                    token_endpoint,
                    data=refresh_data,
                    auth=client_auth,
                    headers={'Content-Type': 'application/x-www-form-urlencoded'},
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                ) as r:
                    if r.status == 200:
                        new_token_data = await r.json()

                        # Merge with existing token data (preserve refresh_token if not provided)
                        if 'refresh_token' not in new_token_data:
                            new_token_data['refresh_token'] = token_data['refresh_token']

                        _normalize_token_expiry(new_token_data)

                        log.debug('Token refresh successful for provider %s', provider)
                        return new_token_data
                    else:
                        error_text = await r.text()
                        log.error(f'Token refresh failed for provider {provider}: {r.status} - {error_text}')
                        return None

        except Exception as e:
            log.error(f'Exception during token refresh for provider {provider}: {e}')
            return None


    async def handle_login(self, request, provider):
        auth_config = await get_oauth_runtime_config()
        if not auth_config.ENABLE_OAUTH:
            raise HTTPException(404)
        if provider not in OAUTH_PROVIDERS:
            raise HTTPException(404)
        # If the provider has a custom redirect URL, use that, otherwise automatically generate one
        client = self.get_client(provider)
        if client is None:
            raise HTTPException(404)
        redirect_uri = (client.server_metadata or {}).get('redirect_uri') or request.url_for(
            'oauth_login_callback', provider=provider
        )

        kwargs = {}
        if auth_config.OAUTH_AUDIENCE:
            kwargs['audience'] = auth_config.OAUTH_AUDIENCE
        if OAUTH_AUTHORIZE_PARAMS:
            kwargs.update(OAUTH_AUTHORIZE_PARAMS)
        if provider == 'google':
            kwargs.update(scope=IDENTITY_SCOPES, include_granted_scopes='false')

        _remember_frontend_origin(request)
        return await client.authorize_redirect(request, redirect_uri, **kwargs)

    async def handle_callback(self, request, provider, response, db=None):
        auth_config = await get_oauth_runtime_config()
        if not auth_config.ENABLE_OAUTH:
            raise HTTPException(404)
        if provider not in OAUTH_PROVIDERS:
            raise HTTPException(404)

        error_message = None
        try:
            client = self.get_client(provider)

            auth_params = {}

            if client:
                if hasattr(client, 'client_id') and OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID:
                    auth_params['client_id'] = client.client_id

            try:
                token = await client.authorize_access_token(request, **auth_params)
            except BadSignatureError:
                # The IdP likely rotated its signing keys and the cached JWKS
                # is stale.  Evict the cached key set so the next attempt
                # fetches fresh keys from the jwks_uri.
                log.warning(
                    'OIDC bad_signature for provider %s — evicting cached JWKS and retrying',
                    provider,
                )
                if hasattr(client, 'server_metadata') and isinstance(client.server_metadata, dict):
                    client.server_metadata.pop('jwks', None)
                try:
                    token = await client.authorize_access_token(request, **auth_params)
                except Exception as retry_exc:
                    detailed_error = _build_oauth_callback_error_message(retry_exc)
                    log.warning(
                        'OAuth callback error during authorize_access_token retry for provider %s: %s',
                        provider,
                        detailed_error,
                        exc_info=True,
                    )
                    raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)
            except Exception as e:
                detailed_error = _build_oauth_callback_error_message(e)
                log.warning(
                    'OAuth callback error during authorize_access_token for provider %s: %s',
                    provider,
                    detailed_error,
                    exc_info=True,
                )
                raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)

            # Try to get userinfo from the token first, some providers include it there
            user_data: UserInfo = token.get('userinfo')
            # Preserve extra claims from the ID token (e.g. roles, groups for
            # Microsoft Entra ID) before the userinfo endpoint possibly overwrites them.
            id_token_claims = dict(user_data) if user_data else {}
            if (
                (not user_data)
                or (auth_config.OAUTH_EMAIL_CLAIM not in user_data)
                or (auth_config.OAUTH_USERNAME_CLAIM not in user_data)
            ):
                user_data: UserInfo = await client.userinfo(token=token)
                # Merge back ID token claims that the userinfo endpoint doesn't
                # return.  Only backfill missing keys so userinfo always wins.
                if user_data and id_token_claims:
                    for key, value in id_token_claims.items():
                        if key not in user_data:
                            user_data[key] = value
            if provider == 'feishu' and isinstance(user_data, dict) and 'data' in user_data:
                user_data = user_data['data']
            if not user_data:
                log.warning('OAuth callback failed for provider %s, user data is missing', provider)
                raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)

            # Extract the "sub" claim, using custom claim if configured
            if auth_config.OAUTH_SUB_CLAIM:
                sub = user_data.get(auth_config.OAUTH_SUB_CLAIM)
            else:
                # Fallback to the default sub claim if not configured
                sub = user_data.get(OAUTH_PROVIDERS[provider].get('sub_claim', 'sub'))
            if not sub:
                log.warning(f'OAuth callback failed, sub is missing: {user_data}')
                raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)
            sub = str(sub)

            oauth_data = {}
            oauth_data[provider] = {
                'sub': sub,
            }

            # Email extraction
            email_claim = auth_config.OAUTH_EMAIL_CLAIM
            email = user_data.get(email_claim, '')
            # We currently mandate that email addresses are provided
            if not email:
                # If the provider is GitHub,and public email is not provided, we can use the access token to fetch the user's email
                if provider == 'github':
                    try:
                        access_token = token.get('access_token')
                        headers = {'Authorization': f'Bearer {access_token}'}
                        async with aiohttp.ClientSession(trust_env=True) as session:
                            async with session.get(
                                'https://api.github.com/user/emails',
                                headers=headers,
                                ssl=AIOHTTP_CLIENT_SESSION_SSL,
                            ) as resp:
                                if resp.ok:
                                    emails = await resp.json()
                                    # use the primary email as the user's email
                                    primary_email = next(
                                        (e['email'] for e in emails if e.get('primary')),
                                        None,
                                    )
                                    if primary_email:
                                        email = primary_email
                                    else:
                                        log.warning('No primary email found in GitHub response')
                                        raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)
                                else:
                                    log.warning('Failed to fetch GitHub email')
                                    raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)
                    except Exception as e:
                        log.warning(f'Error fetching GitHub email: {e}')
                        raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)
                elif ENABLE_OAUTH_EMAIL_FALLBACK:
                    email = f'{provider}@{sub}.local'
                else:
                    log.warning(f'OAuth callback failed, email is missing: {user_data}')
                    raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)

            email = email.lower()
            # If allowed domains are configured, check if the email domain is in the list
            if (
                '*' not in auth_config.OAUTH_ALLOWED_DOMAINS
                and email.split('@')[-1] not in auth_config.OAUTH_ALLOWED_DOMAINS
            ):
                log.warning(f'OAuth callback failed, e-mail domain is not in the list of allowed domains: {user_data}')
                raise HTTPException(400, detail=ERROR_MESSAGES.OAUTH_LOGIN_FAILED)

            # Check if the user exists
            user = await Users.get_user_by_oauth_sub(provider, sub, db=db)
            if not user:
                # If the user does not exist, check if merging is enabled
                if (
                    provider == 'google' and user_data.get('email_verified') is True
                    or provider != 'google' and auth_config.OAUTH_MERGE_ACCOUNTS_BY_EMAIL
                ):
                    # Check if the user exists by email
                    user = await Users.get_user_by_email(email, db=db)
                    if user:
                        # Update the user with the new oauth sub
                        user = await Users.update_user_oauth_by_id(user.id, provider, sub, db=db) or user

            if user:
                provider_oauth = (user.oauth or {}).get(provider) if isinstance(user.oauth, dict) else None
                # Lazy repair for legacy rows that stored numeric provider ids as JSON numbers.
                if isinstance(provider_oauth, dict) and provider_oauth.get('sub') != sub:
                    user = await Users.update_user_oauth_by_id(user.id, provider, sub, db=db) or user

            if user:
                user = await self.update_user_role_from_oauth(
                    request=request,
                    user=user,
                    user_data=user_data,
                    provider=provider,
                    db=db,
                )

                updated_fields = []

                if auth_config.OAUTH_UPDATE_NAME_ON_LOGIN:
                    username_claim = auth_config.OAUTH_USERNAME_CLAIM
                    if username_claim:
                        new_name = user_data.get(username_claim)
                        if new_name and new_name != user.name:
                            updated_user = await Users.update_user_by_id(user.id, {'name': new_name}, db=db)
                            if updated_user:
                                user = updated_user
                                updated_fields.append('name')
                                log.debug('Updated name for user %s', user.email)

                if auth_config.OAUTH_UPDATE_EMAIL_ON_LOGIN:
                    email_claim = auth_config.OAUTH_EMAIL_CLAIM
                    if email_claim:
                        new_email = user_data.get(email_claim)
                        if new_email and new_email.lower() != user.email.lower():
                            existing_user = await Users.get_user_by_email(new_email, db=db)
                            if existing_user:
                                log.error(
                                    f'Cannot update email to {new_email} for user {user.id} because it is already taken.'
                                )
                            elif await Auths.update_email_by_id(user.id, new_email.lower(), db=db):
                                user = await Users.get_user_by_id(user.id, db=db) or user
                                updated_fields.append('email')
                                log.debug('Updated email for user %s', user.id)

                # Update profile picture if enabled and different from current
                if auth_config.OAUTH_UPDATE_PICTURE_ON_LOGIN:
                    picture_claim = auth_config.OAUTH_PICTURE_CLAIM
                    if picture_claim:
                        new_picture_url = user_data.get(
                            picture_claim,
                            OAUTH_PROVIDERS[provider].get('picture_url', ''),
                        )
                        processed_picture_url = await self._process_picture_url(
                            new_picture_url, token.get('access_token')
                        )
                        if processed_picture_url != user.profile_image_url:
                            updated_user = await Users.update_user_profile_image_url_by_id(
                                user.id, processed_picture_url, db=db
                            )
                            if updated_user:
                                user = updated_user
                                updated_fields.append('profile_image_url')
                                log.debug('Updated profile picture for user %s', user.email)

                if updated_fields:
                    await publish_event(
                        request,
                        EVENTS.USER_UPDATED,
                        actor=user,
                        subject_id=user.id,
                        source='oauth',
                        data={'updated_fields': updated_fields, 'provider': provider},
                    )
            else:
                # First user bootstraps as admin; subsequent verified Google users sign up into DEFAULT_USER_ROLE ('pending')
                has_users = await Users.has_users(db=db)
                can_bootstrap = auth_config.ENABLE_OAUTH_SIGNUP and not has_users
                can_google_pending_signup = (
                    auth_config.ENABLE_OAUTH_SIGNUP
                    and has_users
                    and provider == 'google'
                    and user_data.get('email_verified') is True
                )
                if can_bootstrap or can_google_pending_signup:
                    # Check if an existing user with the same email already exists
                    existing_user = await Users.get_user_by_email(email, db=db)
                    if existing_user:
                        raise HTTPException(400, detail=ERROR_MESSAGES.EMAIL_TAKEN)

                    picture_claim = auth_config.OAUTH_PICTURE_CLAIM
                    if picture_claim:
                        picture_url = user_data.get(
                            picture_claim,
                            OAUTH_PROVIDERS[provider].get('picture_url', ''),
                        )
                        picture_url = await self._process_picture_url(picture_url, token.get('access_token'))
                    else:
                        picture_url = '/user.png'
                    username_claim = auth_config.OAUTH_USERNAME_CLAIM

                    name = user_data.get(username_claim)
                    if not name:
                        log.warning('Username claim is missing, using email as name')
                        name = email

                    signup_role = 'admin' if can_bootstrap else (auth_config.DEFAULT_USER_ROLE or 'pending')
                    user = await Auths.insert_new_auth(
                        email=email,
                        password=await get_password_hash(str(uuid.uuid4())),  # Random password, not used
                        name=name,
                        profile_image_url=picture_url,
                        role=signup_role,
                        oauth=oauth_data,
                        db=db,
                        bootstrap_only=can_bootstrap,
                    )

                    if not user:
                        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

                    default_group_id = await Config.get('ui.default_group_id')
                    await apply_default_group_assignment(default_group_id, user.id, db=db)
                    await publish_event(
                        request,
                        EVENTS.USER_CREATED,
                        actor=user,
                        subject_id=user.id,
                        source='oauth',
                        data={'role': user.role, 'provider': provider},
                    )

                else:
                    raise HTTPException(
                        status.HTTP_403_FORBIDDEN,
                        detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                    )

            if auth_config.ENABLE_OAUTH_GROUP_MANAGEMENT:
                await self.update_user_groups(
                    request=request,
                    user=user,
                    user_data=user_data,
                    default_permissions=await Config.get('user.permissions'),
                    db=db,
                )

        except Exception as e:
            log.error(f'Error during OAuth process: {e}')
            error_message = (
                e.detail
                if isinstance(e, HTTPException) and e.detail
                else ERROR_MESSAGES.DEFAULT('Error during OAuth process')
            )

        weai_url = await Config.get('weai.url')
        redirect_base_url = _resolve_frontend_redirect_base(request, weai_url)
        redirect_url = f'{redirect_base_url}/auth'

        if error_message:
            redirect_url = f'{redirect_url}?error={urllib.parse.quote_plus(error_message)}'
            return RedirectResponse(url=redirect_url, headers=response.headers)

        response = RedirectResponse(url=redirect_url, headers=response.headers)

        # Compute cookie expiry from JWT lifetime
        expires_delta = parse_duration(auth_config.JWT_EXPIRES_IN)
        cookie_max_age = int(expires_delta.total_seconds()) if expires_delta else None

        session = None

        try:
            _normalize_token_expiry(token)

            # Enforce max concurrent sessions per user/provider to prevent
            # unbounded growth while allowing multi-device usage
            sessions = await OAuthSessions.get_sessions_by_user_id(user.id, db=db)
            provider_sessions = sorted(
                [session for session in sessions if session.provider == provider],
                key=lambda session: session.created_at,
                reverse=True,
            )
            # Keep the newest sessions up to the limit, prune the rest
            if len(provider_sessions) >= OAUTH_MAX_SESSIONS_PER_USER:
                for old_session in provider_sessions[OAUTH_MAX_SESSIONS_PER_USER - 1 :]:
                    await OAuthSessions.delete_session_by_id(old_session.id, db=db)

            session = await OAuthSessions.create_session(
                user_id=user.id,
                provider=provider,
                token=token,
                db=db,
            )

        except Exception as e:
            log.error(f'Failed to store OAuth session server-side: {e}')

        from weai.utils.mfa import CHALLENGE_COOKIE
        from weai.utils.auth import create_signin_response

        result = await create_signin_response(
            request, user, db=db, source='oauth', oauth_session_id=session.id if session else None, provider=provider
        )
        response.headers['Cache-Control'] = 'no-store'
        if result.get('next_step'):
            response.delete_cookie('token')
            if result['next_step'] == 'pending':
                response.headers['location'] = f'{redirect_url}?pending=1'
            else:
                response.set_cookie(
                    CHALLENGE_COOKIE,
                    result['challenge_token'],
                    max_age=300,
                    httponly=True,
                    path='/api/v1/auths/mfa',
                    secure=WEAI_AUTH_COOKIE_SECURE,
                    samesite=WEAI_AUTH_COOKIE_SAME_SITE,
                )
                response.headers['location'] = f'{redirect_url}?mfa=1'
        else:
            response.set_cookie(
                'token',
                result['token'],
                httponly=False,
                samesite=WEAI_AUTH_COOKIE_SAME_SITE,
                secure=WEAI_AUTH_COOKIE_SECURE,
                **({'max_age': cookie_max_age} if cookie_max_age is not None else {}),
            )
            if session:
                response.set_cookie(
                    'oauth_session_id',
                    session.id,
                    httponly=True,
                    samesite=WEAI_AUTH_COOKIE_SAME_SITE,
                    secure=WEAI_AUTH_COOKIE_SECURE,
                    **({'max_age': cookie_max_age} if cookie_max_age is not None else {}),
                )
            if ENABLE_OAUTH_ID_TOKEN_COOKIE and token.get('id_token'):
                response.set_cookie(
                    'oauth_id_token',
                    token['id_token'],
                    httponly=True,
                    samesite=WEAI_AUTH_COOKIE_SAME_SITE,
                    secure=WEAI_AUTH_COOKIE_SECURE,
                    **({'max_age': cookie_max_age} if cookie_max_age is not None else {}),
                )

        return response

    async def handle_backchannel_logout(self, request, db=None):
        """
        Handle an OIDC Back-Channel Logout request.
        Validates the logout_token, identifies the user, revokes their
        sessions via Redis, and deletes their OAuth sessions.
        Returns a JSONResponse per the OIDC Back-Channel Logout 1.0 spec.
        """
        from fastapi.responses import JSONResponse

        # 1. Extract logout_token from form body
        try:
            form = await request.form()
            logout_token = form.get('logout_token')
        except Exception:
            logout_token = None

        if not logout_token:
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'Missing logout_token parameter'},
            )

        # 2. Peek at unverified issuer to match against configured providers
        try:
            unverified_claims = jwt.decode(logout_token, options={'verify_signature': False})
            token_issuer = unverified_claims.get('iss')
        except Exception as e:
            log.warning(f'Back-channel logout: cannot decode logout_token: {e}')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'Malformed logout_token'},
            )

        if not token_issuer:
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'logout_token missing iss claim'},
            )

        # 3. Find the configured provider whose issuer matches the token
        matched_provider = None
        matched_client = None
        matched_jwks_uri = None

        for provider_name in OAUTH_PROVIDERS:
            client = self.get_client(provider_name)
            if not client:
                continue

            try:
                oidc_config = await client.load_server_metadata()
            except Exception as e:
                log.debug('Back-channel logout: error checking provider %s: %s', provider_name, e)
                continue

            if oidc_config.get('issuer') == token_issuer:
                matched_provider = provider_name
                matched_client = client
                matched_jwks_uri = oidc_config.get('jwks_uri')
                break

        if not matched_provider or not matched_client or not matched_client.client_id or not matched_jwks_uri:
            log.warning(f'Back-channel logout: no configured provider matches issuer {token_issuer}')
            return JSONResponse(
                status_code=400,
                content={
                    'error': 'invalid_request',
                    'error_description': 'No configured provider matches token issuer',
                },
            )

        # 4. Validate the logout_token signature and claims
        try:
            token_kid = jwt.get_unverified_header(logout_token).get('kid')
            if not token_kid:
                raise jwt.InvalidTokenError('logout_token missing kid header')

            try:
                jwk_set = jwt.PyJWKSet.from_dict(await matched_client.fetch_jwk_set())
            except jwt.PyJWTError as e:
                raise jwt.InvalidTokenError(str(e))

            signing_key = next(
                (key for key in jwk_set.keys if key.key_id == token_kid and key.public_key_use in ['sig', None]),
                None,
            )
            if not signing_key:
                raise jwt.InvalidTokenError('no signing key matches the token kid')

            claims = jwt.decode(
                logout_token,
                signing_key.key,
                algorithms=['RS256', 'RS384', 'RS512', 'ES256', 'ES384', 'ES512'],
                audience=matched_client.client_id,
                issuer=token_issuer,
                options={
                    'require': ['iss', 'aud', 'iat', 'events'],
                },
            )
        except jwt.InvalidTokenError as e:
            log.warning(f'Back-channel logout: invalid logout_token: {e}')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': f'Invalid logout_token: {e}'},
            )
        except Exception as e:
            log.error(f'Back-channel logout: error validating logout_token: {e}')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'Failed to validate logout_token'},
            )

        # 5. Validate events claim per spec
        events = claims.get('events', {})
        if 'http://schemas.openid.net/event/backchannel-logout' not in events:
            log.warning('Back-channel logout: missing required backchannel-logout event claim')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'Missing backchannel-logout event claim'},
            )

        # 6. Per spec, back-channel logout tokens MUST NOT contain a nonce
        if 'nonce' in claims:
            log.warning('Back-channel logout: logout_token contains nonce (rejected per spec)')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'logout_token must not contain nonce'},
            )

        # 7. Extract sub and/or sid — at least one must be present
        sub = claims.get('sub')
        sid = claims.get('sid')

        if not sub and not sid:
            log.warning('Back-channel logout: logout_token contains neither sub nor sid')
            return JSONResponse(
                status_code=400,
                content={'error': 'invalid_request', 'error_description': 'logout_token must contain sub or sid'},
            )

        # 8. Identify users to log out
        users_to_logout = []
        if sub:
            user = await Users.get_user_by_oauth_sub(matched_provider, str(sub), db=db)
            if user:
                users_to_logout.append(user)

        if not users_to_logout and sid:
            log.debug('Back-channel logout: no user found by sub, sid-based lookup not yet supported (sid=%s)', sid)

        if not users_to_logout:
            log.debug(
                'Back-channel logout: no matching user for provider=%s, sub=%s, sid=%s', matched_provider, sub, sid
            )
            return JSONResponse(status_code=200, content={})

        # 9. Revoke tokens and delete sessions
        redis = request.app.state.redis
        if not redis:
            log.warning(
                'Back-channel logout: Redis not configured, cannot revoke JWT tokens. '
                'OAuth sessions will be deleted but existing JWTs will remain valid until expiry.'
            )

        revoked_count = 0
        for user in users_to_logout:
            sessions = await OAuthSessions.get_sessions_by_user_id(user.id, db=db)
            for oauth_session in sessions:
                await OAuthSessions.delete_session_by_id(oauth_session.id, db=db)

            if redis:
                await revoke_user_tokens(request, user.id)
                revoked_count += 1

            log.info(
                'Back-channel logout: revoked sessions for user %s (email=%s, provider=%s, sessions_deleted=%s)',
                user.id,
                user.email,
                matched_provider,
                len(sessions),
            )

        log.info(
            'Back-channel logout: completed for %s user(s), %s revocation(s) set', len(users_to_logout), revoked_count
        )
        return JSONResponse(status_code=200, content={})
