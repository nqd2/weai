from __future__ import annotations

import asyncio
import logging
import os

from fastapi import HTTPException, Request

from weai.env import (
    ENABLE_FORWARD_USER_INFO_HEADERS,
    ENABLE_TOOL_SERVERS,
    FORWARD_SESSION_INFO_HEADER_CHAT_ID,
    FORWARD_SESSION_INFO_HEADER_MESSAGE_ID,
)
from weai.models.config import Config
from weai.models.users import UserModel
from weai.utils.access_control import has_connection_access
from weai.utils.headers import bearer_auth_header, get_custom_headers, include_user_info_headers, normalize_bearer_token
from weai.utils.mcp.client import MCPClient, OAuthTokenAuth
from weai.utils.network_policy import is_string_allowed
from weai.utils.oauth.sso_manager import get_system_oauth_token

log = logging.getLogger(__name__)


async def build_tool_server_headers(
    connection: dict,
    request,
    user,
    server_id: str = '',
    metadata: dict | None = None,
) -> tuple[dict, dict]:
    """Build auth headers and cookies for a tool server connection.

    Handles bearer, session, system_oauth, and oauth_2.1 auth types plus
    custom header interpolation and user-info forwarding.
    Shared by MCP and OpenAPI paths.

    Returns (headers, cookies).
    """
    metadata = metadata or {}

    from weai.integrations.google_workspace import (
        GoogleWorkspaceConnectionError, get_google_workspace_service, official_google_service,
    )
    if official_google_service(connection):
        from weai.models.users import Users
        current_user = await Users.get_user_by_id(user.id)
        if current_user is None or current_user.role not in {'admin', 'user'} or not await has_connection_access(current_user, connection):
            raise HTTPException(status_code=403, detail='Workspace connection access denied')
        try:
            token = await get_google_workspace_service().get_access_token(user.id)
        except GoogleWorkspaceConnectionError as error:
            raise HTTPException(status_code=error.status_code, detail=error.code) from error
        expected = metadata.get('google_workspace_target')
        if expected and (expected.get('url') != connection.get('url') or any(
            expected.get(key) != token[key] for key in ('connection_id', 'generation')
        )):
            from weai.utils.mcp.client import MCPToolExecutionError
            raise MCPToolExecutionError('Workspace connection changed before invocation; regenerate the request')
        # Official profiles never forward session cookies, static keys or
        # interpolated Authorization overrides to Google.
        return bearer_auth_header(token['access_token']), {}

    auth_type = connection.get('auth_type', 'bearer')
    headers = {}
    cookies = getattr(request, 'cookies', {}) if connection.get('forward_cookies', False) else {}

    if auth_type == 'bearer':
        headers.update(bearer_auth_header(connection.get('key', '')))
    elif auth_type == 'session':
        headers.update(bearer_auth_header(request.state.token.credentials))
    elif auth_type == 'system_oauth':
        oauth_token = await get_system_oauth_token(request, user)
        if oauth_token:
            headers.update(bearer_auth_header(oauth_token.get('access_token', '')))
    elif auth_type in ('oauth_2.1', 'oauth_2.1_static'):
        try:
            splits = server_id.split(':')
            oauth_server_id = splits[-1] if len(splits) > 1 else server_id
            connection_type = connection.get('type', 'openapi')
            oauth_token = await request.app.state.oauth_client_manager.get_oauth_token(
                user.id, f'{connection_type}:{oauth_server_id}', connection=connection
            )
            if oauth_token:
                headers.update(bearer_auth_header(oauth_token.get('access_token', '')))
        except Exception as e:
            log.error(f'Error getting OAuth token: {e}')

    # Interpolate template vars in custom connection headers
    connection_headers = connection.get('headers', None)
    if connection_headers and isinstance(connection_headers, dict):
        for key, value in (await get_custom_headers(connection_headers, user, metadata)).items():
            headers['Authorization' if key.lower() == 'authorization' else key] = value

    # Add user info headers if enabled
    if ENABLE_FORWARD_USER_INFO_HEADERS and user:
        headers = include_user_info_headers(headers, user)
        if metadata.get('chat_id'):
            headers[FORWARD_SESSION_INFO_HEADER_CHAT_ID] = metadata['chat_id']
        if metadata.get('message_id'):
            headers[FORWARD_SESSION_INFO_HEADER_MESSAGE_ID] = metadata['message_id']

    return headers, cookies


async def connect_mcp_server(
    request,
    server_id: str,
    user,
    extra_params: dict,
) -> tuple[MCPClient, list[dict]] | None:
    """Resolve an MCP server connection, authenticate, and return (client, tool_specs).

    Returns None if the server is not found or access is denied.
    """
    if not ENABLE_TOOL_SERVERS:
        log.debug('MCP resolution skipped: external plugins are disabled')
        return None

    mcp_server_connection = None
    for server_connection in await Config.get('tool_server.connections', []):
        if server_connection.get('type', '') == 'mcp' and (server_connection.get('info') or {}).get('id') == server_id:
            mcp_server_connection = server_connection
            break

    if not mcp_server_connection or not (mcp_server_connection.get('config') or {}).get('enable'):
        log.error(f'MCP server with id {server_id} not found')
        return None

    if not await has_connection_access(user, mcp_server_connection):
        log.warning(f'Access denied to MCP server {server_id} for user {user.id}')
        return None

    metadata = extra_params.get('__metadata__', {})
    client = None

    async def get_headers():
        current = mcp_server_connection
        from weai.integrations.google_workspace import official_google_service
        if official_google_service(mcp_server_connection):
            matches = [entry for entry in await Config.get('tool_server.connections', [])
                       if entry.get('type') == 'mcp' and (entry.get('info') or {}).get('id') == server_id]
            if (len(matches) != 1 or matches[0].get('url') != mcp_server_connection.get('url')
                    or not (matches[0].get('config') or {}).get('enable')):
                raise HTTPException(status_code=403, detail='Workspace connection changed; reconnect the tool')
            current = matches[0]
        headers, _ = await build_tool_server_headers(
            current, request, user, server_id=server_id,
            metadata={**metadata, 'google_workspace_target': getattr(client, 'expected_workspace_binding', None)},
        )
        return headers

    from weai.integrations.google_workspace import official_google_service
    google_service = official_google_service(mcp_server_connection)
    # Validate before connecting and resolve again for every outbound request,
    # including tools/list and calls after a token refresh or disconnect.
    if google_service:
        await get_headers()
    auth = OAuthTokenAuth(get_headers) if google_service or mcp_server_connection.get('auth_type') == 'system_oauth' else None
    headers = {} if auth else await get_headers()

    if not auth and mcp_server_connection.get('auth_type') in ('oauth_2.1', 'oauth_2.1_static') and not headers.get('Authorization'):
        raise HTTPException(status_code=401, detail='Auth required')

    client = MCPClient(
        event_caller=extra_params.get('__event_call__') if metadata.get('session_id') else None,
        server_name=server_id,
    )
    mcp_url = mcp_server_connection.get('url', '')
    server_config = mcp_server_connection.get('config') or {}
    client.google_workspace_service = google_service
    client.mcp_url = mcp_url
    client.confirm_mutating_tools = False if server_config.get('confirm_mutating_tools') is False else True
    client.workspace_invocation_lock = asyncio.Lock()

    function_name_filter_list = (mcp_server_connection.get('config') or {}).get('function_name_filter_list', '')
    if isinstance(function_name_filter_list, str):
        function_name_filter_list = [name for name in function_name_filter_list.split(',') if name.strip()]

    from weai.utils.mcp.tool_cache import mcp_tool_cache

    cache_user_id = getattr(user, 'id', None) or ''
    cached = mcp_tool_cache.get(server_id, mcp_url, function_name_filter_list, cache_user_id)
    if cached is not None and hasattr(client, 'configure_lazy_connect'):
        client.instructions = cached.instructions
        client.tool_definitions = cached.tool_definitions
        client.configure_lazy_connect(
            url=mcp_url,
            headers=headers if headers else None,
            auth=auth,
        )
        return client, cached.tool_specs

    try:
        await client.connect(
            url=mcp_url,
            headers=headers if headers else None,
            auth=auth,
        )

        tool_specs = await client.list_tool_specs()
        if google_service:
            from weai.utils.mcp.google_workspace_policy import tool_policy
            tool_specs = [spec for spec in tool_specs if tool_policy(google_service, spec['name']) != 'blocked']
            client.tool_definitions = {
                name: definition for name, definition in client.tool_definitions.items()
                if tool_policy(google_service, name) != 'blocked'
            }
        if function_name_filter_list:
            tool_specs = [spec for spec in tool_specs if is_string_allowed(spec['name'], function_name_filter_list)]
            client.tool_definitions = {
                name: tool
                for name, tool in client.tool_definitions.items()
                if is_string_allowed(name, function_name_filter_list)
            }
        mcp_tool_cache.set(
            server_id,
            mcp_url,
            function_name_filter_list,
            cache_user_id,
            tool_specs=tool_specs,
            tool_definitions=getattr(client, 'tool_definitions', {}) or {},
            instructions=getattr(client, 'instructions', None),
        )
        return client, tool_specs
    except BaseException:
        await client.disconnect()
        raise
