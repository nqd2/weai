"""OAuth login, client authorization/callback, and back-channel logout routes."""

from __future__ import annotations

import logging

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from weai.env import ENABLE_OAUTH_BACKCHANNEL_LOGOUT, ENABLE_TOOL_SERVERS
from weai.integrations.google_workspace.registry import PROVIDER as WORKSPACE_PROVIDER
from weai.integrations.google_workspace.registry import configured_official_connection
from weai.internal.db import get_async_session
from weai.models.config import Config
from weai.utils.auth import get_verified_user
from weai.utils.oauth.crypto import decrypt_data, encrypt_data
from weai.utils.oauth.discovery import (
    OAuthClientInformationFull,
    apply_connection_oauth_options,
    get_oauth_client_info_with_dynamic_client_registration,
    get_oauth_client_info_with_static_credentials,
)

log = logging.getLogger(__name__)

router = APIRouter()


async def register_client(request: Request, client_id: str) -> bool:
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    server_type, server_id = client_id.split(':', 1)

    connection = None
    connection_idx = None

    tool_server_connections = await Config.get('tool_server.connections', []) or []
    for idx, conn in enumerate(tool_server_connections):
        if conn.get('type', 'openapi') == server_type:
            info = conn.get('info') or {}
            if info.get('id') == server_id:
                connection = conn
                connection_idx = idx
                break

    if connection is None or connection_idx is None:
        log.warning(f'Unable to locate MCP tool server configuration for client {client_id} during re-registration')
        return False

    server_url = connection.get('url')
    auth_type = connection.get('auth_type', 'none')
    oauth_scope = (connection.get('info') or {}).get('oauth_scope') or (connection.get('config') or {}).get(
        'oauth_scope'
    )
    oauth_server_key = (connection.get('config') or {}).get('oauth_server_key')

    try:
        if auth_type == 'oauth_2.1_static':
            info = connection.get('info') or {}
            oauth_client_id = info.get('oauth_client_id') or ''
            oauth_client_secret = info.get('oauth_client_secret') or ''
            if not oauth_client_id or not oauth_client_secret:
                existing_client_info = info.get('oauth_client_info', '')
                if not existing_client_info:
                    log.error(f'No stored OAuth client info for static client {client_id}')
                    return False
                existing_data = decrypt_data(existing_client_info)
                oauth_client_id = oauth_client_id or existing_data.get('client_id', '')
                oauth_client_secret = oauth_client_secret or existing_data.get('client_secret', '')
            oauth_client_info = await get_oauth_client_info_with_static_credentials(
                request,
                client_id,
                server_url,
                oauth_client_id=oauth_client_id,
                oauth_client_secret=oauth_client_secret,
                oauth_scope=oauth_scope,
            )
        else:
            oauth_client_info = await get_oauth_client_info_with_dynamic_client_registration(
                request,
                client_id,
                server_url,
                oauth_server_key,
                oauth_scope=oauth_scope,
            )
    except InvalidToken:
        log.error(
            'OAuth client re-registration failed for %s: InvalidToken. '
            'Stored OAuth client data is invalid; reconnect this tool server.',
            client_id,
        )
        return False
    except Exception as e:
        log.error(
            'OAuth client re-registration failed for %s: %s',
            client_id,
            f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
        )
        return False

    try:
        connections = await Config.get('tool_server.connections', []) or []
        connections[connection_idx] = {
            **connection,
            'info': {
                **(connection.get('info') or {}),
                'oauth_client_info': encrypt_data(oauth_client_info.model_dump(mode='json')),
            },
        }
        await Config.upsert({'tool_server.connections': connections})
    except Exception as e:
        log.error(f'Failed to persist updated OAuth client info for tool server {client_id}: {e}')
        return False

    oauth_client_manager = request.app.state.oauth_client_manager
    oauth_client_manager.remove_client(client_id)
    oauth_client_info = OAuthClientInformationFull(
        **apply_connection_oauth_options(connection, oauth_client_info.model_dump(mode='json'))
    )
    oauth_client_manager.add_client(client_id, oauth_client_info)
    log.info('Re-registered OAuth client %s for tool server', client_id)
    return True


@router.get('/oauth/clients/{client_id}/authorize')
async def oauth_client_authorize(
    client_id: str,
    request: Request,
    response: Response,
    user=Depends(get_verified_user),
):
    if client_id == WORKSPACE_PROVIDER:
        raise HTTPException(status_code=404)
    from weai.integrations.google_workspace.registry import configured_cli_service

    if await configured_cli_service(client_id):
        from weai.integrations.google_workspace import get_google_workspace_service

        return await get_google_workspace_service().begin_authorization(
            request,
            user,
            return_to=request.query_params.get('return_to'),
        )

    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    if await configured_official_connection(client_id):
        from weai.integrations.google_workspace import get_google_workspace_service

        return await get_google_workspace_service().begin_authorization(
            request,
            user,
            return_to=request.query_params.get('return_to'),
        )
    oauth_client_manager = request.app.state.oauth_client_manager
    client = await oauth_client_manager.get_client(client_id)
    client_info = await oauth_client_manager.get_client_info(client_id)
    if client is None or client_info is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    if not await oauth_client_manager._preflight_authorization_url(client, client_info):
        log.info('Detected invalid OAuth client %s; attempting re-registration', client_id)

        registered = await register_client(request, client_id)
        if not registered:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='Failed to re-register OAuth client',
            )

        client = await oauth_client_manager.get_client(client_id)
        client_info = await oauth_client_manager.get_client_info(client_id)
        if client is None or client_info is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client unavailable after re-registration',
            )

        if not await oauth_client_manager._preflight_authorization_url(client, client_info):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client registration is still invalid after re-registration',
            )

    return await oauth_client_manager.handle_authorize(request, client_id=client_id, user_id=user.id)


@router.get('/oauth/clients/{client_id}/callback')
async def oauth_client_callback(
    client_id: str,
    request: Request,
    response: Response,
):
    if client_id == WORKSPACE_PROVIDER:
        raise HTTPException(status_code=404)
    # Picker also uses this registered callback when MCP tools are disabled.
    is_workspace_state = request.query_params.get('state', '').startswith('gw1.')
    if (client_id == 'mcp:google-drive' and is_workspace_state) or await configured_official_connection(client_id):
        from weai.integrations.google_workspace import get_google_workspace_service

        return await get_google_workspace_service().complete_authorization(request)
    if is_workspace_state:
        raise HTTPException(status_code=400, detail='Invalid Google Workspace callback')
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    return await request.app.state.oauth_client_manager.handle_callback(
        request,
        client_id=client_id,
        response=response,
    )


@router.get('/oauth/{provider}/login')
async def oauth_login(provider: str, request: Request):
    return await request.app.state.oauth_manager.handle_login(request, provider)


@router.get('/oauth/{provider}/login/callback')
@router.get('/oauth/{provider}/callback')  # Legacy endpoint
async def oauth_login_callback(
    provider: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_async_session),
):
    """Handle the OAuth provider callback."""
    return await request.app.state.oauth_manager.handle_callback(request, provider, response, db=db)


@router.post('/oauth/backchannel-logout')
async def oauth_backchannel_logout(
    request: Request,
    db: AsyncSession = Depends(get_async_session),
):
    if not ENABLE_OAUTH_BACKCHANNEL_LOGOUT:
        raise HTTPException(status_code=404)
    return await request.app.state.oauth_manager.handle_backchannel_logout(request, db=db)
