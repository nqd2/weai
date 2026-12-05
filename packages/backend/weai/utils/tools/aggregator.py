from __future__ import annotations

import logging
import re

from fastapi import Request

from weai.config.webui_chat import BYPASS_ADMIN_ACCESS_CONTROL
from weai.env import ENABLE_TOOLS, ENABLE_TOOL_SERVERS
from weai.models.access_grants import AccessGrants
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.tools import Tools
from weai.models.users import UserModel
from weai.utils.access_control import has_connection_access, has_permission
from weai.utils.network_policy import is_string_allowed
from weai.utils.plugin import (
    get_tool_contents_cache,
    get_tools_cache,
    load_tool_module_by_id,
    set_tool_module_in_cache,
)
from weai.utils.tools.mcp_loader import build_tool_server_headers
from weai.utils.tools.openapi_servers import execute_tool_server, get_tool_servers
from weai.utils.tools.schema_compiler import (
    clean_openai_tool_schema,
    get_async_tool_function_and_apply_extra_params,
    guard_tool_enabled,
)

log = logging.getLogger(__name__)


async def get_tools(request: Request, tool_ids: list[str], user: UserModel, extra_params: dict) -> dict[str, dict]:
    """Load tools for the given tool_ids, checking access control."""
    if not tool_ids:
        return {}

    enabled_ids = [
        tool_id for tool_id in tool_ids if (ENABLE_TOOL_SERVERS if tool_id.startswith('server:') else ENABLE_TOOLS)
    ]
    if len(enabled_ids) != len(tool_ids):
        log.debug('Excluded tools disabled by plugin configuration')
    tool_ids = enabled_ids
    if not tool_ids:
        return {}

    tools_dict = {}

    # Get user's group memberships for access control checks
    user_group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}

    # Batch-fetch all DB tools in one query instead of one per tool_id
    local_tool_ids = [tool_id for tool_id in tool_ids if not tool_id.startswith('server:')]
    tool_models = await Tools.get_tools_by_ids(local_tool_ids) if local_tool_ids else {}

    for tool_id in tool_ids:
        tool = tool_models.get(tool_id)
        if tool:
            if not tool.is_active:
                continue
            # Check access control for local tools
            if (
                not (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL)
                and tool.user_id != user.id
                and not await AccessGrants.has_access(
                    user_id=user.id,
                    resource_type='tool',
                    resource_id=tool.id,
                    permission='read',
                    user_group_ids=user_group_ids,
                )
            ):
                log.warning(f'Access denied to tool {tool_id} for user {user.id}')
                continue

            tools_cache = get_tools_cache(request)
            tool_contents_cache = get_tool_contents_cache(request)
            module = tools_cache.get(tool_id)
            if module is None or tool_contents_cache.get(tool_id) != tool.content:
                module, _, source_module = await load_tool_module_by_id(tool_id, content=tool.content)
                set_tool_module_in_cache(request, tool_id, tool.content, module, source_module)

            __user__ = {
                **extra_params['__user__'],
            }

            # Set valves for the tool
            if hasattr(module, 'valves') and hasattr(module, 'Valves'):
                valves = await Tools.get_tool_valves_by_id(tool_id) or {}
                module.valves = module.Valves(**valves)
            if hasattr(module, 'UserValves'):
                __user__['valves'] = module.UserValves(  # type: ignore
                    **await Tools.get_user_valves_by_id_and_user_id(tool_id, user.id)
                )

            for spec in tool.specs:
                # TODO: Fix hack for OpenAI API
                # Some times breaks OpenAI but others don't. Leaving the comment
                for val in spec.get('parameters', {}).get('properties', {}).values():
                    if val.get('type') == 'str':
                        val['type'] = 'string'

                # Remove internal reserved parameters (e.g. __id__, __user__)
                spec['parameters']['properties'] = {
                    key: val for key, val in spec['parameters']['properties'].items() if not key.startswith('__')
                }

                # convert to function that takes only model params and inserts custom params
                function_name = spec['name']
                tool_function = getattr(module, function_name)
                callable = await get_async_tool_function_and_apply_extra_params(
                    tool_function,
                    {
                        **extra_params,
                        '__id__': tool_id,
                        '__user__': __user__,
                    },
                )
                callable = guard_tool_enabled(tool_id, callable)

                # TODO: Support Pydantic models as parameters
                if callable.__doc__ and callable.__doc__.strip() != '':
                    s = re.split(':(param|return)', callable.__doc__, 1)
                    spec['description'] = s[0]
                else:
                    spec['description'] = function_name

                tool_dict = {
                    'tool_id': tool_id,
                    'callable': callable,
                    'spec': spec,
                    # Misc info
                    'metadata': {
                        'file_handler': hasattr(module, 'file_handler') and module.file_handler,
                        'citation': hasattr(module, 'citation') and module.citation,
                    },
                }

                # Handle function name collisions
                while function_name in tools_dict:
                    log.warning(f'Tool {function_name} already exists in another tools!')
                    # Prepend tool ID to function name
                    function_name = f'{tool_id}_{function_name}'

                tool_dict['spec'] = {**tool_dict['spec'], 'name': function_name}
                tools_dict[function_name] = tool_dict
        else:
            if tool_id.startswith('server:'):
                splits = tool_id.split(':')

                if len(splits) == 2:
                    type = 'openapi'
                    server_id = splits[1]
                elif len(splits) == 3:
                    type = splits[1]
                    server_id = splits[2]

                server_id_splits = server_id.split('|')
                if len(server_id_splits) == 2:
                    server_id = server_id_splits[0]
                    function_names = server_id_splits[1].split(',')

                if type == 'openapi':
                    tool_server_data = None
                    for server in await get_tool_servers(request):
                        if server['id'] == server_id:
                            tool_server_data = server
                            break

                    if tool_server_data is None:
                        log.warning(f'Tool server data not found for {server_id}')
                        continue

                    tool_server_idx = tool_server_data.get('idx', 0)
                    connections = await Config.get('tool_server.connections', [])
                    if tool_server_idx >= len(connections):
                        log.warning(
                            f'Tool server index {tool_server_idx} out of range '
                            f'(have {len(connections)} connections), skipping server {server_id}'
                        )
                        continue
                    tool_server_connection = connections[tool_server_idx]

                    # Check access control for tool server
                    if not await has_connection_access(user, tool_server_connection, user_group_ids):
                        log.warning(f'Access denied to tool server {server_id} for user {user.id}')
                        continue

                    specs = tool_server_data.get('specs', [])
                    function_name_filter_list = tool_server_connection.get('config', {}).get(
                        'function_name_filter_list', ''
                    )

                    if isinstance(function_name_filter_list, str):
                        function_name_filter_list = function_name_filter_list.split(',')

                    for spec in specs:
                        function_name = spec['name']
                        if function_name_filter_list:
                            if not is_string_allowed(function_name, function_name_filter_list):
                                # Skip this function
                                continue

                        metadata = extra_params.get('__metadata__', {})

                        async def make_tool_function(function_name, tool_server_data, connection, server_id, metadata):
                            async def tool_function(**kwargs):
                                headers, cookies = await build_tool_server_headers(
                                    connection, request, user, server_id=server_id, metadata=metadata
                                )
                                headers.setdefault('Content-Type', 'application/json')
                                return await execute_tool_server(
                                    url=tool_server_data['url'],
                                    headers=headers,
                                    cookies=cookies,
                                    name=function_name,
                                    params=kwargs,
                                    server_data=tool_server_data,
                                )

                            return tool_function

                        tool_function = await make_tool_function(
                            function_name, tool_server_data, tool_server_connection, server_id, metadata
                        )

                        callable = await get_async_tool_function_and_apply_extra_params(
                            tool_function,
                            {},
                        )

                        tool_dict = {
                            'tool_id': tool_id,
                            'callable': callable,
                            'spec': clean_openai_tool_schema(spec),
                            # Misc info
                            'type': 'external',
                        }

                        # Handle function name collisions
                        while function_name in tools_dict:
                            log.warning(f'Tool {function_name} already exists in another tools!')
                            # Prepend server ID to function name
                            function_name = f'{server_id}_{function_name}'

                        tool_dict['spec'] = {**tool_dict['spec'], 'name': function_name}
                        tools_dict[function_name] = tool_dict

                else:
                    continue

    return tools_dict
