"""Non-HTTP service helpers for tool listing and tool creation."""

from __future__ import annotations

import logging
import time
from typing import Optional

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from weai.config.paths_storage import CACHE_DIR
from weai.config.webui_chat import BYPASS_ADMIN_ACCESS_CONTROL
from weai.constants import ERROR_MESSAGES
from weai.env import ENABLE_TOOLS, ENABLE_TOOL_SERVERS
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.tools import ToolForm, ToolResponse, Tools, ToolUserResponse
from weai.utils.access_control import filter_allowed_access_grants, has_connection_access, has_permission
from weai.utils.network_policy import is_string_allowed
from weai.utils.plugin import (
    get_tools_cache,
    load_tool_module_by_id,
    replace_imports,
    set_tool_module_in_cache,
)
from weai.utils.tools.openapi_servers import get_tool_servers
from weai.utils.tools.schema_compiler import get_tool_specs as get_local_tool_specs

log = logging.getLogger(__name__)


async def list_accessible_tools(
    request: Request,
    query: Optional[str] = None,
    user=None,
    db: AsyncSession | None = None,
) -> list[ToolUserResponse]:
    tools = []
    bypass_access_control = user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL
    user_group_ids = (
        set()
        if bypass_access_control
        else {group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)}
    )

    # Local Tools
    if ENABLE_TOOLS:
        tools_cache = get_tools_cache(request)
        for tool in await Tools.get_tools(
            defer_content=True,
            active_only=True,
            db=db,
            user_id=None if bypass_access_control else user.id,
            user_group_ids=user_group_ids,
        ):
            tool_module = tools_cache.get(tool.id)
            has_user_valves = (
                hasattr(tool_module, 'UserValves')
                if tool_module
                else (tool.meta.has_user_valves if tool.meta else False)
            )
            tools.append(
                ToolUserResponse(
                    **{
                        **tool.model_dump(),
                        'has_user_valves': has_user_valves,
                    }
                )
            )

    # OpenAPI Tool Servers
    server_connections = {}
    for server in await get_tool_servers(request):
        server_idx = server.get('idx', 0)
        connections = await Config.get('tool_server.connections', [])
        if server_idx >= len(connections):
            log.warning(
                f'Tool server index {server_idx} out of range '
                f'(have {len(connections)} connections), skipping server {server.get("id")}'
            )
            continue
        connection = connections[server_idx]
        server_id = f'server:{server.get("id")}'
        server_connections[server_id] = connection

        function_name_filter_list = (connection.get('config') or {}).get('function_name_filter_list', '')
        if isinstance(function_name_filter_list, str):
            function_name_filter_list = function_name_filter_list.split(',')

        tools.append(
            ToolUserResponse(
                **{
                    'id': server_id,
                    'user_id': server_id,
                    'name': server.get('openapi', {}).get('info', {}).get('title', 'Tool Server'),
                    'meta': {
                        'description': server.get('openapi', {}).get('info', {}).get('description', ''),
                    },
                    'specs': [
                        spec
                        for spec in server.get('specs', [])
                        if not function_name_filter_list or is_string_allowed(spec['name'], function_name_filter_list)
                    ],
                    'updated_at': int(time.time()),
                    'created_at': int(time.time()),
                }
            )
        )

    # Google Workspace CLI Integrations (gdrive, gdocs, gsheets, gslides, gmail)
    gworkspace_cli_enabled = bool(await Config.get('google_workspace.cli.enable', False))
    if gworkspace_cli_enabled:
        from weai.integrations.google_workspace import (
            CLI_SERVICE_NAMES,
            configured_cli_service,
            get_google_workspace_service,
        )

        workspace_status = await get_google_workspace_service().get_status(user.id)
        cli_auth_map = workspace_status.get('cli_services') or {}
        for cli_name in CLI_SERVICE_NAMES:
            cli_conn = await configured_cli_service(cli_name)
            if not cli_conn:
                continue
            tool_id = f'server:gworkspace:{cli_name}'
            server_connections[tool_id] = cli_conn
            info = cli_conn.get('info') or {}
            tools.append(
                ToolUserResponse(
                    **{
                        'id': tool_id,
                        'user_id': tool_id,
                        'name': info.get('name', cli_name),
                        'meta': {
                            'description': info.get('description', ''),
                        },
                        'updated_at': int(time.time()),
                        'created_at': int(time.time()),
                        'authenticated': bool(cli_auth_map.get(cli_name)),
                    }
                )
            )

    # MCP Tool Servers (suppress legacy official Google Workspace MCP when CLI mode is active)
    official_google_urls: frozenset[str] = frozenset()
    if gworkspace_cli_enabled:
        from weai.integrations.google_workspace import OFFICIAL_ENDPOINTS

        official_google_urls = frozenset(OFFICIAL_ENDPOINTS)

    for server in (await Config.get('tool_server.connections', [])) if ENABLE_TOOL_SERVERS else []:
        if server.get('type', 'openapi') == 'mcp' and (server.get('config') or {}).get('enable'):
            server_url = str(server.get('url') or '').strip().rstrip('/')
            if official_google_urls and server_url in official_google_urls:
                continue
            info = server.get('info') or {}
            server_id = info.get('id')
            auth_type = server.get('auth_type', 'none')

            session_token = None
            if auth_type in ('oauth_2.1', 'oauth_2.1_static') and server_id:
                splits = server_id.split(':')
                server_id = splits[-1] if len(splits) > 1 else server_id

                session_token = await request.app.state.oauth_client_manager.get_oauth_token(
                    user.id, f'mcp:{server_id}', connection=server
                )

            tool_id = f'server:mcp:{info.get("id")}'
            server_connections[tool_id] = server

            tools.append(
                ToolUserResponse(
                    **{
                        'id': tool_id,
                        'user_id': tool_id,
                        'name': info.get('name', 'MCP Tool Server'),
                        'meta': {
                            'description': info.get('description', ''),
                        },
                        'updated_at': int(time.time()),
                        'created_at': int(time.time()),
                        **(
                            {
                                'authenticated': session_token is not None,
                            }
                            if auth_type in ('oauth_2.1', 'oauth_2.1_static')
                            else {}
                        ),
                    }
                )
            )

    if not bypass_access_control:
        tools = [
            tool
            for tool in tools
            if not str(tool.id).startswith('server:')
            or await has_connection_access(
                user,
                server_connections[str(tool.id)],
                user_group_ids,
            )
        ]

    if query:
        q = query.casefold()
        tools = [tool for tool in tools if q in (tool.name or '').casefold()]

    return tools


async def create_tool_from_source(
    request: Request,
    form_data: ToolForm,
    user,
    db: AsyncSession | None = None,
) -> ToolResponse | None:
    """Create a new tool from user-supplied Python source code."""
    if user.role != 'admin' and not (
        await has_permission(user.id, 'workspace.tools', await Config.get('user.permissions'), db=db)
        or await has_permission(
            user.id,
            'workspace.tools_import',
            await Config.get('user.permissions'),
            db=db,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    if not form_data.id.isidentifier():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Only alphanumeric characters and underscores are allowed in the id',
        )

    form_data.id = form_data.id.lower()

    tools = await Tools.get_tool_by_id(form_data.id, db=db)
    if tools is None:
        try:
            form_data.access_grants = await filter_allowed_access_grants(
                await Config.get('user.permissions'),
                user.id,
                user.role,
                form_data.access_grants,
                resource_type='tool',
            )

            form_data.content = replace_imports(form_data.content)
            tool_module, frontmatter, source_module = await load_tool_module_by_id(
                form_data.id, content=form_data.content
            )
            form_data.meta.manifest = frontmatter
            form_data.meta.has_user_valves = hasattr(tool_module, 'UserValves')

            specs = get_local_tool_specs(tool_module)
            tools = await Tools.insert_new_tool(user.id, form_data, specs, db=db, module=tool_module)

            tool_cache_dir = CACHE_DIR / 'tools' / form_data.id
            tool_cache_dir.mkdir(parents=True, exist_ok=True)

            if tools:
                set_tool_module_in_cache(request, tools.id, tools.content, tool_module, source_module)
                await publish_event(
                    request,
                    EVENTS.TOOL_CREATED,
                    actor=user,
                    subject_id=tools.id,
                    data={'name': tools.name},
                )
                return tools
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Error creating tools'),
                )
        except HTTPException:
            raise
        except Exception as e:
            log.exception(f'Failed to load the tool by id {form_data.id}: {e}')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT(e, 'Error creating tool'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ID_TAKEN,
        )
