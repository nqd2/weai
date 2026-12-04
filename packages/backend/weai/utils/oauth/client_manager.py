from __future__ import annotations

import asyncio
import hashlib
import logging
import urllib
import uuid
from datetime import datetime, timedelta
from typing import Optional

import aiohttp
from authlib.integrations.starlette_client import OAuth
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, status
from starlette.responses import RedirectResponse

from weai.config.webui_chat import OAUTH_CLIENT_TIMEOUT
from weai.env import AIOHTTP_CLIENT_ALLOW_REDIRECTS, AIOHTTP_CLIENT_SESSION_SSL, ENABLE_TOOL_SERVERS
from weai.integrations.google_workspace.registry import (
    GOOGLE_WORKSPACE_TOOL_IDS,
    PROVIDER as WORKSPACE_PROVIDER,
    configured_official_connection,
    official_google_service,
)
from weai.models.config import Config
from weai.models.oauth_sessions import OAuthSessions
from weai.retrieval.web.utils import assert_identity_encoding, get_ssrf_safe_session, validate_url
from weai.utils.auth import get_optional_verified_user_from_request, get_verified_user_by_id
from weai.utils.json_codec import JSONCodec
from weai.utils.oauth.crypto import (
    _build_oauth_callback_error_message,
    _normalize_token_expiry,
    _remember_frontend_origin,
    _resolve_frontend_redirect_base,
    decrypt_data,
    encrypt_data,
)
from weai.utils.oauth.discovery import (
    OAuthClientInformationFull,
    apply_connection_oauth_options,
    build_oauth_request_params,
    get_parsed_and_base_url,
    recover_oauth_client_metadata,
    resolve_oauth_client_info,
    should_send_oauth_resource,
)
from weai.utils.oauth.sso_provisioning import get_oauth_runtime_config

log = logging.getLogger(__name__)


class OAuthClientManager:
    def __init__(self, app):
        self.oauth = OAuth()
        self.app = app
        self.clients = {}

    def add_client(self, client_id, oauth_client_info: OAuthClientInformationFull):
        kwargs = {
            'name': client_id,
            'client_id': oauth_client_info.client_id,
            'client_secret': oauth_client_info.client_secret,
            'client_kwargs': {
                'follow_redirects': True,
                **({'timeout': int(OAUTH_CLIENT_TIMEOUT)} if OAUTH_CLIENT_TIMEOUT else {}),
                **({'scope': oauth_client_info.scope} if oauth_client_info.scope else {}),
                **(
                    {'token_endpoint_auth_method': oauth_client_info.token_endpoint_auth_method}
                    if oauth_client_info.token_endpoint_auth_method
                    else {}
                ),
            },
            'server_metadata_url': (oauth_client_info.issuer if oauth_client_info.issuer else None),
        }

        # Defense-in-depth: when the server metadata is already known, pass the
        # authorization/token endpoints explicitly so authlib does not rely solely
        # on refetching server_metadata_url (which may be missing/unreachable) to
        # resolve them. Prevents RuntimeError: Missing "authorize_url". (#26647)
        server_metadata = oauth_client_info.server_metadata
        if server_metadata is not None:
            if getattr(server_metadata, 'authorization_endpoint', None):
                kwargs['authorize_url'] = str(server_metadata.authorization_endpoint)
            if getattr(server_metadata, 'token_endpoint', None):
                kwargs['access_token_url'] = str(server_metadata.token_endpoint)

        # Default to S256 for OAuth 2.1 (PKCE is mandatory per RFC 9700)
        kwargs['code_challenge_method'] = 'S256'

        # Only remove PKCE if metadata explicitly excludes S256
        if (
            oauth_client_info.server_metadata
            and oauth_client_info.server_metadata.code_challenge_methods_supported
            and isinstance(
                oauth_client_info.server_metadata.code_challenge_methods_supported,
                list,
            )
            and 'S256' not in oauth_client_info.server_metadata.code_challenge_methods_supported
        ):
            del kwargs['code_challenge_method']

        self.clients[client_id] = {
            'client': self.oauth.register(**kwargs),
            'client_info': oauth_client_info,
        }
        return self.clients[client_id]

    async def ensure_client_from_config(self, client_id):
        """
        Lazy-load an OAuth client from the current TOOL_SERVER_CONNECTIONS
        config if it hasn't been registered on this node yet.
        """
        if not ENABLE_TOOL_SERVERS:
            raise HTTPException(status_code=403, detail='Tool servers are disabled')

        if client_id in self.clients:
            return self.clients[client_id]['client']

        try:
            connections = await Config.get('tool_server.connections', [])
        except Exception:
            connections = []

        for connection in connections or []:
            if connection.get('type', 'openapi') != 'mcp':
                continue
            if connection.get('auth_type', 'none') not in ('oauth_2.1', 'oauth_2.1_static'):
                continue

            server_id = (connection.get('info') or {}).get('id')
            if not server_id:
                continue

            expected_client_id = f'mcp:{server_id}'
            if client_id != expected_client_id:
                continue

            oauth_client_info = (connection.get('info') or {}).get('oauth_client_info', '')
            if not oauth_client_info and not official_google_service(connection):
                continue

            try:
                oauth_client_info = resolve_oauth_client_info(connection)
                oauth_client_info = await recover_oauth_client_metadata(connection, oauth_client_info)
                oauth_client_info = apply_connection_oauth_options(connection, oauth_client_info)
                return self.add_client(expected_client_id, OAuthClientInformationFull(**oauth_client_info))['client']
            except InvalidToken:
                log.error(
                    'Failed to lazily add OAuth client %s from config: InvalidToken. '
                    'Stored OAuth client data is invalid; reconnect this tool server. '
                    'Is WEAI_SECRET_KEY set and unchanged?',
                    expected_client_id,
                )
                continue
            except Exception as e:
                log.error(
                    'Failed to lazily add OAuth client %s from config: %s',
                    expected_client_id,
                    f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
                )
                continue

        return None

    def remove_client(self, client_id):
        if client_id in self.clients:
            del self.clients[client_id]
            log.info('Removed OAuth client %s', client_id)

        if hasattr(self.oauth, '_clients'):
            if client_id in self.oauth._clients:
                self.oauth._clients.pop(client_id, None)

        if hasattr(self.oauth, '_registry'):
            if client_id in self.oauth._registry:
                self.oauth._registry.pop(client_id, None)

        return True

    async def _preflight_authorization_url(self, client, client_info: OAuthClientInformationFull) -> bool:
        # TODO: Replace this logic with a more robust OAuth client registration validation
        # Only perform preflight checks for Starlette OAuth clients
        if not hasattr(client, 'create_authorization_url'):
            return True

        redirect_uri = None
        if client_info.redirect_uris:
            redirect_uri = str(client_info.redirect_uris[0])

        try:
            kwargs = build_oauth_request_params(client_info)
            auth_data = await client.create_authorization_url(redirect_uri=redirect_uri, **kwargs)
            authorization_url = auth_data.get('url')

            if not authorization_url:
                return True
        except Exception as e:
            log.debug('Skipping OAuth preflight for client %s: %s', client_info.client_id, e)
            return True

        try:
            async with aiohttp.ClientSession(trust_env=True) as session:
                async with session.get(
                    authorization_url,
                    allow_redirects=AIOHTTP_CLIENT_ALLOW_REDIRECTS,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                ) as resp:
                    if resp.status < 400:
                        return True

                    # Bot challenge pages echo the request URL, so their keywords say nothing about the client
                    if resp.headers.get('cf-mitigated'):
                        log.debug('Skipping OAuth preflight for client %s: bot challenge', client_info.client_id)
                        return True

                    response_text = await resp.text()

                    error = None
                    error_description = ''

                    content_type = resp.headers.get('content-type', '')
                    if 'application/json' in content_type:
                        try:
                            payload = JSONCodec.loads(response_text)
                            error = payload.get('error')
                            error_description = payload.get('error_description', '')
                        except Exception:
                            pass
                    else:
                        error_description = response_text

                    error_message = f'{error or ""} {error_description or ""}'.lower()

                    if any(
                        keyword in error_message
                        for keyword in (
                            'invalid_client',
                            'invalid client',
                            'client id',
                            'redirect_uri',
                            'redirect uri',
                        )
                    ):
                        log.warning(
                            f'OAuth client preflight detected invalid registration for {client_info.client_id}: {error} {error_description}'
                        )

                        return False
        except Exception as e:
            log.debug('Skipping OAuth preflight network check for client %s: %s', client_info.client_id, e)

        return True

    async def get_client(self, client_id):
        if not ENABLE_TOOL_SERVERS:
            raise HTTPException(status_code=403, detail='Tool servers are disabled')

        if client_id not in self.clients:
            await self.ensure_client_from_config(client_id)

        client = self.clients.get(client_id)
        return client['client'] if client else None

    async def get_client_info(self, client_id):
        if not ENABLE_TOOL_SERVERS:
            raise HTTPException(status_code=403, detail='Tool servers are disabled')

        if client_id not in self.clients:
            await self.ensure_client_from_config(client_id)

        client = self.clients.get(client_id)
        return client['client_info'] if client else None

    async def get_server_metadata_url(self, client_id):
        client = await self.get_client(client_id)
        if not client:
            return None

        return client._server_metadata_url if hasattr(client, '_server_metadata_url') else None

    async def get_oauth_token(self, user_id: str, client_id: str, force_refresh: bool = False, *, connection=None):
        """
        Get a valid OAuth token for the user, automatically refreshing if needed.

        Args:
            user_id: The user ID
            client_id: The OAuth client ID (provider)
            force_refresh: Force token refresh even if current token appears valid

        Returns:
            dict: OAuth token data with access_token, or None if no valid token available
        """
        if client_id == WORKSPACE_PROVIDER:
            return None
        if connection is None:
            connection = await configured_official_connection(client_id)
        if official_google_service(connection):
            from weai.integrations.google_workspace import GoogleWorkspaceConnectionError, get_google_workspace_service

            try:
                return await get_google_workspace_service().get_access_token(user_id, force_refresh=force_refresh)
            except GoogleWorkspaceConnectionError as exc:
                if exc.status_code in (401, 403):
                    return None
                raise
        if client_id in {'mcp:' + alias for alias in GOOGLE_WORKSPACE_TOOL_IDS.values()}:
            # Retired alias grants may belong to another Google identity or
            # carry broad scopes. Reconfiguring a destination cannot revive them.
            return None
        try:
            # Get the OAuth session
            session = await OAuthSessions.get_session_by_provider_and_user_id(client_id, user_id)
            if not session:
                log.warning(f'No OAuth session found for user {user_id}, client_id {client_id}')
                return None

            granted_scope = session.token.get('scope') or ''
            granted_scopes = granted_scope.split() if isinstance(granted_scope, str) else granted_scope
            if any(str(scope).startswith('https://www.googleapis.com/auth/drive') for scope in granted_scopes):
                return None  # Drive credentials are consumed only by the verified authority.

            if (
                force_refresh
                or session.expires_at is None
                or datetime.now() + timedelta(minutes=5) >= datetime.fromtimestamp(session.expires_at)
            ):
                log.debug('Token refresh needed for user %s, client_id %s', user_id, session.provider)
                refreshed_token = await self._refresh_token(session)
                if refreshed_token:
                    return refreshed_token
                else:
                    log.warning(
                        f'Token refresh failed for user {user_id}, client_id {session.provider}, deleting session {session.id}'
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
        auth_config = await get_oauth_runtime_config()
        client_id = session.provider
        token_data = session.token

        if not token_data.get('refresh_token'):
            log.warning(f'No refresh token available for session {session.id}')
            return None

        try:
            client = await self.get_client(client_id)
            if not client:
                log.error(f'No OAuth client found for provider {client_id}')
                return None

            metadata = await client.load_server_metadata()
            token_endpoint = metadata.get('token_endpoint') or client.access_token_url
            if not token_endpoint:
                log.error(f'No token endpoint found for client_id {client_id}')
                return None

            # Prepare refresh request
            refresh_data = {
                'grant_type': 'refresh_token',
                'refresh_token': token_data['refresh_token'],
                'client_id': client.client_id,
            }
            client_info = await self.get_client_info(client_id)
            if should_send_oauth_resource(client_info):
                refresh_data['resource'] = client_info.resource

            client_auth = None
            if hasattr(client, 'client_secret') and client.client_secret:
                if client.client_kwargs.get('token_endpoint_auth_method') == 'client_secret_basic':
                    client_auth = aiohttp.BasicAuth(client.client_id, client.client_secret)
                    # Some providers reject a body client_id next to Basic as a second credential (#19415)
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

                        log.debug('Token refresh successful for client_id %s', client_id)
                        return new_token_data
                    else:
                        error_text = await r.text()
                        log.error(f'Token refresh failed for client_id {client_id}: {r.status} - {error_text}')
                        return None

        except Exception as e:
            log.error(f'Exception during token refresh for client_id {client_id}: {e}')
            return None

    async def handle_authorize(self, request, client_id: str, user_id: str) -> RedirectResponse:
        client = await self.get_client(client_id)
        if client is None:
            raise HTTPException(404)
        client_info = await self.get_client_info(client_id)
        if client_info is None:
            # get_client registers client_info too
            client_info = await self.get_client_info(client_id)
        if client_info is None:
            raise HTTPException(404)

        redirect_uri = client_info.redirect_uris[0] if client_info.redirect_uris else None
        redirect_uri_str = str(redirect_uri) if redirect_uri else None
        # Pass explicit scope/resource parameters for providers that require them.
        kwargs = build_oauth_request_params(client_info)
        try:
            auth_data = await client.create_authorization_url(redirect_uri_str, **kwargs)
            if not auth_data.get('state'):
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail='OAuth authorization state was not generated',
                )
            # Keep the URL out of the session cookie; long scope lists push it past the browser size limit
            authorization_url = auth_data.pop('url')
            auth_data['user_id'] = user_id
            _remember_frontend_origin(request)
            await client.save_authorize_data(request, redirect_uri=redirect_uri_str, **auth_data)
            return RedirectResponse(authorization_url, status_code=302)
        except RuntimeError as e:
            # authlib raises RuntimeError('Missing "authorize_url" value') when the
            # authorization endpoint could not be resolved from server metadata.
            # Surface a clear 400 instead of an uncaught 500 for clients that were
            # registered before discovery was validated. (#26647)
            log.error(f'OAuth authorize failed for client {client_id}: {e}')
            raise HTTPException(
                status_code=400,
                detail=(
                    'OAuth authorization endpoint could not be resolved for this '
                    'client. Re-register the MCP server; its OAuth discovery '
                    'documents may be missing or unreachable.'
                ),
            )

    async def handle_callback(self, request, client_id: str, response):
        client = await self.get_client(client_id)
        if client is None:
            raise HTTPException(404)

        error_message = None
        state = request.query_params.get('state')
        user_id = None
        try:
            client_info = await self.get_client_info(client_id)
            state_data = await client.framework.get_state_data(request.session, state) if state else None
            user_id = state_data.get('user_id') if state_data else None
            if not user_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail='OAuth callback state is invalid or expired',
                )

            if not await get_verified_user_by_id(user_id):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail='OAuth callback user is not authorized',
                )

            request_user = await get_optional_verified_user_from_request(request)
            if request_user and request_user.id != user_id:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail='OAuth callback user does not match authenticated session',
                )

            # Note: Do NOT pass client_id/client_secret explicitly here.
            # The Authlib client already has these configured during add_client().
            # Passing them again causes Authlib to concatenate them (e.g., "ID1,ID1"),
            # which results in 401 errors from the token endpoint. (Fix for #19823)
            token_kwargs = {}
            if should_send_oauth_resource(client_info):
                token_kwargs['resource'] = client_info.resource
            token = await client.authorize_access_token(request, **token_kwargs)

            # Validate that we received a proper token response
            # If token exchange failed (e.g., 401), we may get an error response instead
            if token and not token.get('access_token'):
                error_desc = token.get('error_description', token.get('error', 'Unknown error'))
                error_message = f'Token exchange failed: {error_desc}'
                log.error('Invalid token response for client_id %s: %s', client_id, error_desc)
                token = None

            if token:
                try:
                    _normalize_token_expiry(token)

                    # Clean up any existing sessions for this user/client_id first
                    sessions = await OAuthSessions.get_sessions_by_user_id(user_id)
                    for session in sessions:
                        if session.provider == client_id:
                            await OAuthSessions.delete_session_by_id(session.id)

                    session = await OAuthSessions.create_session(
                        user_id=user_id,
                        provider=client_id,
                        token=token,
                    )
                    log.info('Stored OAuth session server-side for user %s, client_id %s', user_id, client_id)
                except Exception as e:
                    error_message = 'Failed to store OAuth session server-side'
                    log.error(f'Failed to store OAuth session server-side: {e}')
            else:
                if not error_message:
                    error_message = 'Failed to obtain OAuth token'
                log.warning(error_message)
        except Exception as e:
            error_message = _build_oauth_callback_error_message(e)
            log.warning(
                'OAuth callback error for user_id=%s client_id=%s: %s',
                user_id,
                client_id,
                error_message,
                exc_info=True,
            )
        finally:
            if state and client is not None:
                await client.framework.clear_state_data(request.session, state)

        weai_url = await Config.get('weai.url')
        redirect_url = _resolve_frontend_redirect_base(request, weai_url)

        if error_message:
            log.debug(error_message)
            redirect_url = f'{redirect_url}/?error={urllib.parse.quote_plus(error_message)}'
            return RedirectResponse(url=redirect_url, headers=response.headers)

        response = RedirectResponse(url=redirect_url, headers=response.headers)
        return response
