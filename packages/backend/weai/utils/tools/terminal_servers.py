from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlencode

import aiohttp
from fastapi import HTTPException, Request

from weai.env import AIOHTTP_CLIENT_SESSION_SSL, ENABLE_TOOL_SERVERS, REDIS_KEY_PREFIX
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.users import UserModel
from weai.tools.file_view_tools import display_file
from weai.utils.access_control import has_connection_access
from weai.utils.headers import bearer_auth_header, get_custom_headers, normalize_bearer_token
from weai.utils.json_codec import JSONCodec
from weai.utils.oauth.sso_manager import get_system_oauth_token
from weai.utils.terminals import (
    TERMINAL_CONTEXT_HEADER,
    get_terminal_server_url,
    terminal_context_available,
    terminal_context_config,
    terminal_context_id,
)
from weai.utils.tools.openapi_servers import execute_tool_server, get_tool_servers_data
from weai.utils.tools.schema_compiler import (
    clean_openai_tool_schema,
    get_async_tool_function_and_apply_extra_params,
    get_builtin_tool_spec,
)

log = logging.getLogger(__name__)


async def get_terminal_cwd(
    base_url: str,
    headers: dict,
    cookies: dict | None = None,
) -> str | None:
    """Fetch the current working directory from a terminal server."""
    try:
        cwd_url = f'{base_url.rstrip("/")}/files/cwd'
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=5),
            trust_env=True,
        ) as session:
            async with session.get(
                cwd_url, headers=headers, cookies=cookies or {}, ssl=AIOHTTP_CLIENT_SESSION_SSL
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get('cwd')
    except Exception as e:
        log.debug('Failed to fetch terminal CWD: %s', e)
    return None


async def get_terminal_system_prompt(
    base_url: str,
    headers: dict,
    cookies: dict | None = None,
) -> str | None:
    """Fetch the system prompt from a terminal server.

    Checks ``/api/config`` for the ``system`` feature flag first;
    only fetches ``/system`` if the flag is present.  Returns *None*
    silently when the server doesn't support the endpoint.
    """
    base = base_url.rstrip('/')
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=3),
            trust_env=True,
        ) as session:
            # 1. Check feature flag
            async with session.get(
                f'{base}/api/config', headers=headers, cookies=cookies or {}, ssl=AIOHTTP_CLIENT_SESSION_SSL
            ) as resp:
                if resp.status != 200:
                    return None
                config = await resp.json()
                if not config.get('features', {}).get('system'):
                    return None

            # 2. Fetch system prompt
            async with session.get(
                f'{base}/system', headers=headers, cookies=cookies or {}, ssl=AIOHTTP_CLIENT_SESSION_SSL
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get('prompt')
    except Exception as e:
        log.debug('Failed to fetch terminal system prompt: %s', e)
    return None


async def set_terminal_servers(request: Request):
    """Load and cache OpenAPI specs from all TERMINAL_SERVER_CONNECTIONS."""
    if not ENABLE_TOOL_SERVERS:
        return []

    connections = await Config.get('terminal_server.connections', []) or []

    # Build server configs compatible with get_tool_servers_data
    # Terminal connections store id/name at top level; translate to info dict
    server_configs = []
    for connection in connections:
        if not connection.get('url'):
            continue

        enabled = connection.get('enabled', True)

        base_url = get_terminal_server_url(connection)

        server_configs.append(
            {
                'url': base_url,
                'key': normalize_bearer_token(connection.get('key', '')),
                'auth_type': connection.get('auth_type', 'bearer'),
                'path': connection.get('path', '/openapi.json'),
                'spec_type': 'url',
                # get_tool_servers_data reads config.enable to filter active servers
                'config': {'enable': enabled},
                'info': {
                    'id': connection.get('id', ''),
                    'name': connection.get('name', ''),
                },
            }
        )

    request.app.state.TERMINAL_SERVERS = await get_tool_servers_data(server_configs)

    # Fetch system prompts concurrently (runs at cache time, not per-request)
    connections_by_id = {c.get('id'): c for c in connections if c.get('id')}

    async def _fetch_system_prompt(server):
        connection = connections_by_id.get(server.get('id'))
        if not connection:
            return
        headers = {}
        if connection.get('auth_type', 'bearer') == 'bearer':
            headers.update(bearer_auth_header(connection.get('key', '')))
        if connection.get('policy_id'):
            headers['X-User-Id'] = 'system'
        prompt = await get_terminal_system_prompt(server['url'], headers)
        if prompt:
            server['system_prompt'] = prompt

    await asyncio.gather(
        *[_fetch_system_prompt(s) for s in request.app.state.TERMINAL_SERVERS],
        return_exceptions=True,
    )

    if request.app.state.redis is not None:
        await request.app.state.redis.set(
            f'{REDIS_KEY_PREFIX}:terminal_servers', JSONCodec.dumps(request.app.state.TERMINAL_SERVERS)
        )

    return request.app.state.TERMINAL_SERVERS


async def get_terminal_servers(request: Request):
    """Return cached terminal server specs, loading if needed."""
    if not ENABLE_TOOL_SERVERS:
        return []

    terminal_servers = None
    if request.app.state.redis is not None:
        try:
            data = await request.app.state.redis.get(f'{REDIS_KEY_PREFIX}:terminal_servers')
            if data is not None:
                terminal_servers = JSONCodec.loads(data)
                connections = await Config.get('terminal_server.connections', []) or []
                if terminal_servers or not any(
                    connection.get('url') and connection.get('enabled', True) for connection in connections
                ):
                    request.app.state.TERMINAL_SERVERS = terminal_servers
                else:
                    terminal_servers = None
        except Exception as e:
            log.error(f'Error fetching terminal_servers from Redis: {e}')

    if terminal_servers is None:
        terminal_servers = await set_terminal_servers(request)

    return terminal_servers


async def get_terminal_tools(
    request: Request,
    terminal_id: str,
    user: UserModel,
    extra_params: dict,
) -> dict[str, dict] | tuple[dict[str, dict], str | None]:
    """Resolve tools for a terminal server identified by terminal_id.

    - Finds the connection in TERMINAL_SERVER_CONNECTIONS
    - Checks access_grants
    - Loads specs from cache
    - Builds callables that route through the terminal proxy
    """
    if not ENABLE_TOOL_SERVERS:
        return {}

    connections = await Config.get('terminal_server.connections', []) or []
    connection = next(
        (terminal_connection for terminal_connection in connections if terminal_connection.get('id') == terminal_id),
        None,
    )
    if connection is None:
        raise RuntimeError(f"Terminal server '{terminal_id}' not found")
    if not connection.get('enabled', True):
        raise RuntimeError(f"Terminal server '{terminal_id}' is disabled")

    user_group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    if not await has_connection_access(user, connection, user_group_ids):
        raise RuntimeError(f'Access denied to terminal {terminal_id}')

    # Find the cached spec data for this terminal
    terminal_servers = await get_terminal_servers(request)
    server_data = next((server for server in terminal_servers if server.get('id') == terminal_id), None)
    if server_data is None:
        raise RuntimeError(f"Terminal server '{terminal_id}' is unavailable")

    specs = server_data.get('specs', [])
    if not specs:
        raise RuntimeError(f"Terminal server '{terminal_id}' has no available tools")

    # Build auth headers
    auth_type = connection.get('auth_type', 'bearer')
    cookies = getattr(request, 'cookies', {}) if connection.get('forward_cookies', False) else {}
    headers = {'Content-Type': 'application/json', 'X-User-Id': user.id}

    if auth_type == 'bearer':
        headers.update(bearer_auth_header(connection.get('key', '')))
    elif auth_type == 'session':
        headers.update(bearer_auth_header(request.state.token.credentials))
    elif auth_type == 'system_oauth':
        oauth_token = extra_params.get('__oauth_token__', None)
        if oauth_token:
            headers.update(bearer_auth_header(oauth_token.get('access_token', '')))
    # auth_type == "none": no Authorization header

    # Use chat_id as the per-session key for cwd tracking
    metadata = extra_params.get('__metadata__', {})
    terminal_context = 'automation' if metadata.get('automation_id') else 'chat'
    if not terminal_context_available(connection, terminal_context):
        raise RuntimeError(f"Terminal server '{terminal_id}' is not available for {terminal_context}")

    session_id = metadata.get('chat_id')
    if session_id:
        headers['X-Session-Id'] = session_id

    context_id = terminal_context_id(connection, metadata, terminal_context)
    config = terminal_context_config(connection, terminal_context)
    if isinstance(config, dict) and config.get('context_id') in {'chat_id', 'automation_id'} and not context_id:
        raise RuntimeError(f"Terminal server '{terminal_id}' requires a saved {terminal_context} context")
    if context_id:
        headers[TERMINAL_CONTEXT_HEADER] = context_id

    # Fetch live with the user's credentials so prompt changes apply without a restart
    connection_config = connection.get('config') or {}
    terminal_cwd = None
    if connection_config.get('working_directory_context', True):
        terminal_cwd, system_prompt = await asyncio.gather(
            get_terminal_cwd(server_data['url'], headers, cookies),
            get_terminal_system_prompt(server_data['url'], headers, cookies),
        )
    else:
        system_prompt = await get_terminal_system_prompt(server_data['url'], headers, cookies)
    if not system_prompt:
        system_prompt = server_data.get('system_prompt')

    tools_dict = {}
    for spec in specs:
        function_name = spec['name']
        tool_spec = clean_openai_tool_schema(
            get_builtin_tool_spec(display_file) if function_name == 'display_file' else spec
        )

        if function_name == 'run_command' and terminal_cwd:
            tool_spec['description'] = (
                tool_spec.get('description', '') + f'\n\nThe current working directory is: {terminal_cwd}'
            )

        async def make_tool_function(fn_name, srv_data, hdrs, cks):
            async def tool_function(**kwargs):
                params = dict(kwargs)
                if fn_name == 'display_file':
                    params.pop('page', None)
                return await execute_tool_server(
                    url=srv_data['url'],
                    headers=hdrs,
                    cookies=cks,
                    name=fn_name,
                    params=params,
                    server_data=srv_data,
                )

            return tool_function

        tool_function = await make_tool_function(function_name, server_data, headers, cookies)
        callable = await get_async_tool_function_and_apply_extra_params(tool_function, {})

        tools_dict[function_name] = {
            'tool_id': f'terminal:{terminal_id}',
            'callable': callable,
            'spec': tool_spec,
            'type': 'terminal',
            'user_shell_tools': connection_config.get('user_shell_tools', 'auto'),
        }

    return tools_dict, system_prompt
