from __future__ import annotations

import asyncio
import logging
import re
from typing import Literal, Optional

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from weai.config.webui_chat import BYPASS_ADMIN_ACCESS_CONTROL, IFRAME_CSP
from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL, AIOHTTP_CLIENT_TIMEOUT, ENABLE_TOOLS
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.internal.db import get_async_session
from weai.models.access_grants import AccessGrants
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.tools import (
    ToolAccessResponse,
    ToolForm,
    ToolModel,
    ToolResponse,
    Tools,
    ToolUserResponse,
)
from weai.routers.tools.service import create_tool_from_source, list_accessible_tools
from weai.utils.access_control import (
    has_connection_access,
    has_permission,
    validate_access_grants,
)
from weai.utils.auth import get_admin_user, get_verified_user
from weai.utils.mcp.apps import app_csp, ui_resource_uri, verify_app_binding
from weai.utils.mcp.client import tool_visible_to
from weai.utils.plugin import (
    get_tool_contents_cache,
    get_tool_module_from_cache,
    get_tools_cache,
    load_tool_module_by_id,
    replace_imports,
    set_tool_module_in_cache,
)
from weai.utils.tools.mcp_loader import connect_mcp_server
from weai.utils.tools.schema_compiler import get_tool_specs as get_local_tool_specs

log = logging.getLogger(__name__)

router = APIRouter()


async def get_tool_module(request, tool_id, load_from_db=True):
    """
    Get the tool module by its ID.
    """
    tool_module, _ = await get_tool_module_from_cache(request, tool_id, load_from_db)
    return tool_module


async def can_change_tool_code(user, db):
    return user.role == 'admin' or (
        await has_permission(user.id, 'workspace.tools', await Config.get('user.permissions'), db=db)
        or await has_permission(user.id, 'workspace.tools_import', await Config.get('user.permissions'), db=db)
    )


@router.get('/', response_model=list[ToolUserResponse])
async def get_tools(
    request: Request,
    query: Optional[str] = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await list_accessible_tools(request, query=query, user=user, db=db)


@router.get('/id/{id}/specs')
async def get_tool_specs(request: Request, id: str, user=Depends(get_verified_user)):
    """Discover tools for an accessible connection. Supports Google Workspace CLI and MCP."""
    if id.startswith('server:gworkspace:'):
        from weai.agent_runtime.google_workspace_cli_tools import CLI_TOOL_HANDLERS
        from weai.integrations.google_workspace import cli_name_from_tool_id, configured_cli_service
        from weai.utils.tools.schema_compiler import get_builtin_tool_spec

        cli = cli_name_from_tool_id(id)
        connection = await configured_cli_service(cli) if cli else None
        if not cli or not connection or not await has_connection_access(user, connection):
            raise HTTPException(status_code=404, detail='Tool not found')
        ro_fn, mut_fn = CLI_TOOL_HANDLERS[cli]
        return {
            'specs': [
                {'name': spec['name'], 'description': spec.get('description', '')}
                for spec in (get_builtin_tool_spec(ro_fn), get_builtin_tool_spec(mut_fn))
            ]
        }

    if not id.startswith('server:mcp:'):
        raise HTTPException(status_code=404, detail='Tool not found')

    try:
        # Keep connect, discovery and cleanup in one task for the MCP transport.
        async with asyncio.timeout(15):
            result = await connect_mcp_server(request, id.removeprefix('server:mcp:'), user, {})
            if result is None:
                raise HTTPException(status_code=404, detail='Tool not found')
            client, specs = result
            try:
                return {'specs': [{'name': spec['name'], 'description': spec.get('description', '')} for spec in specs]}
            finally:
                await client.disconnect()
    except HTTPException:
        raise
    except TimeoutError:
        raise HTTPException(status_code=504, detail='Tool discovery timed out')
    except Exception:
        log.exception('Failed to discover tool specs')
        raise HTTPException(status_code=502, detail='Unable to load tools')


# Get Tool List


class MCPAppRPCForm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tool_name: str
    binding: str = Field(min_length=64, max_length=64, pattern='^[a-f0-9]{64}$')
    method: Literal['tools/call', 'resources/read', 'resources/list', 'ui/resource']
    params: dict

    @model_validator(mode='after')
    def validate_params(self):
        params = self.params
        keys = {
            'tools/call': {'name', 'arguments'},
            'resources/read': {'uri'},
            'resources/list': {'cursor'},
            'ui/resource': set(),
        }
        if params.keys() - keys[self.method]:
            raise ValueError('Invalid app request parameters')
        if self.method == 'tools/call' and (
            not isinstance(params.get('name'), str) or not isinstance(params.get('arguments', {}), dict)
        ):
            raise ValueError('Invalid tool call')
        if self.method == 'resources/read' and not isinstance(params.get('uri'), str):
            raise ValueError('Invalid resource URI')
        if (
            self.method == 'resources/list'
            and params.get('cursor') is not None
            and not isinstance(params['cursor'], str)
        ):
            raise ValueError('Invalid resource cursor')
        return self


@router.post('/id/{id}/mcp/app/rpc')
async def mcp_app_rpc(request: Request, id: str, form_data: MCPAppRPCForm, user=Depends(get_verified_user)):
    server_id = id.removeprefix('server:mcp:')
    if not id.startswith('server:mcp:') or not verify_app_binding(server_id, form_data.tool_name, form_data.binding):
        raise HTTPException(status_code=403, detail='Invalid app binding. Run the tool again.')
    params = form_data.params

    try:
        async with asyncio.timeout(60):
            connection = await connect_mcp_server(request, server_id, user, {})
            if connection is None:
                raise HTTPException(status_code=404, detail='Tool not found')
            client, _ = connection
            try:
                origin = client.tool_definitions.get(form_data.tool_name)
                if not origin or not ui_resource_uri(origin) or not tool_visible_to(origin, 'model'):
                    raise HTTPException(status_code=403, detail='App tool is unavailable')
                if form_data.method == 'ui/resource':
                    document, ui = await client.read_ui_resource(ui_resource_uri(origin))
                    return {
                        'html': document,
                        'ui': ui,
                        'tool': origin,
                        'csp': app_csp(ui),
                        'additional_csp': IFRAME_CSP,
                    }
                if form_data.method == 'tools/call':
                    if getattr(client, 'google_workspace_service', None):
                        raise HTTPException(status_code=403, detail='Workspace calls must use the approved chat or document flow')
                    target = client.tool_definitions.get(params['name'])
                    if not target or not tool_visible_to(target, 'app'):
                        raise HTTPException(status_code=403, detail='Tool is unavailable to this app')
                    return await client.call_tool_raw(params['name'], params.get('arguments', {}))
                if form_data.method == 'resources/read':
                    return await client.read_resource(params['uri'])
                result = await client.client.list_resources(cursor=params.get('cursor'))
                return result.model_dump(mode='json', by_alias=True, exclude_none=True)
            finally:
                await client.disconnect()
    except HTTPException:
        raise
    except TimeoutError:
        raise HTTPException(status_code=504, detail='MCP app request timed out')
    except Exception as error:
        log.warning('MCP app request failed: %s', type(error).__name__)
        raise HTTPException(status_code=502, detail='MCP app request failed')


@router.get('/list', response_model=list[ToolAccessResponse])
async def get_tool_list(user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    if not ENABLE_TOOLS:
        return []

    bypass_access_control = user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL
    user_group_ids = (
        set()
        if bypass_access_control
        else {group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)}
    )
    tools = await Tools.get_tools(
        defer_content=True,
        db=db,
        user_id=None if bypass_access_control else user.id,
        user_group_ids=user_group_ids,
    )

    result = []
    for tool in tools:
        has_write = (
            bypass_access_control
            or user.id == tool.user_id
            or any(
                g.permission == 'write'
                and (
                    (g.principal_type == 'user' and (g.principal_id == user.id or g.principal_id == '*'))
                    or (g.principal_type == 'group' and g.principal_id in user_group_ids)
                )
                for g in tool.access_grants
            )
        )
        result.append(
            ToolAccessResponse(
                **tool.model_dump(),
                write_access=has_write,
            )
        )
    return result


@router.post('/id/{id}/toggle', response_model=ToolResponse)
async def toggle_tool_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    tool = await Tools.get_tool_by_id(id, db=db)
    if tool is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    if not (
        (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL)
        or tool.user_id == user.id
        or await AccessGrants.has_access(
            user_id=user.id, resource_type='tool', resource_id=id, permission='write', db=db
        )
    ):
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.UNAUTHORIZED)

    tool = await Tools.toggle_tool_by_id(id, db=db)
    if tool is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    await publish_event(
        request,
        EVENTS.TOOL_ENABLED if tool.is_active else EVENTS.TOOL_DISABLED,
        actor=user,
        subject_id=tool.id,
        data={'name': tool.name},
    )
    return tool


# Load Function From Link


class LoadUrlForm(BaseModel):
    url: HttpUrl


def github_url_to_raw_url(url: str) -> str:
    # Handle 'tree' (folder) URLs (add main.py at the end)
    m1 = re.match(r'https://github\.com/([^/]+)/([^/]+)/tree/([^/]+)/(.*)', url)
    if m1:
        org, repo, branch, path = m1.groups()
        return f'https://raw.githubusercontent.com/{org}/{repo}/refs/heads/{branch}/{path.rstrip("/")}/main.py'

    # Handle 'blob' (file) URLs
    m2 = re.match(r'https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.*)', url)
    if m2:
        org, repo, branch, path = m2.groups()
        return f'https://raw.githubusercontent.com/{org}/{repo}/refs/heads/{branch}/{path}'

    # No match; return as-is
    return url


@router.post('/load/url', response_model=dict | None)
async def load_tool_from_url(request: Request, form_data: LoadUrlForm, user=Depends(get_admin_user)):
    # NOTE: This is NOT a SSRF vulnerability:
    # This endpoint is admin-only (see get_admin_user), meant for *trusted* internal use,
    # and does NOT accept untrusted user input. Access is enforced by authentication.

    url = str(form_data.url)
    if not url:
        raise HTTPException(status_code=400, detail='Please enter a valid URL')

    url = github_url_to_raw_url(url)
    url_parts = url.rstrip('/').split('/')

    file_name = url_parts[-1]
    tool_name = (
        file_name[:-3]
        if (file_name.endswith('.py') and (not file_name.startswith(('main.py', 'index.py', '__init__.py'))))
        else url_parts[-2]
        if len(url_parts) > 1
        else 'function'
    )

    try:
        async with aiohttp.ClientSession(
            trust_env=True, timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT)
        ) as session:
            async with session.get(
                url, headers={'Content-Type': 'application/json'}, ssl=AIOHTTP_CLIENT_SESSION_SSL
            ) as resp:
                if resp.status != 200:
                    raise HTTPException(status_code=resp.status, detail='Failed to fetch the tool')
                data = await resp.text()
                if not data:
                    raise HTTPException(status_code=400, detail='No data received from the URL')
        return {
            'name': tool_name,
            'content': data,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=ERROR_MESSAGES.DEFAULT(e, 'Error fetching tool'),
        )


# Export Tools


@router.get('/export', response_model=list[ToolModel])
async def export_tools(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if user.role != 'admin' and not await has_permission(
        user.id,
        'workspace.tools_export',
        await Config.get('user.permissions'),
        db=db,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    bypass_access_control = user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL
    return await Tools.get_tools(
        db=db,
        user_id=None if bypass_access_control else user.id,
        permission='write',
    )


@router.post('/create', response_model=ToolResponse | None)
async def create_new_tools(
    request: Request,
    form_data: ToolForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await create_tool_from_source(request, form_data, user, db)


@router.get('/id/{id}', response_model=ToolAccessResponse | None)
async def get_tools_by_id(id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    tools = await Tools.get_tool_by_id(id, db=db)

    if tools:
        if (
            user.role == 'admin'
            or tools.user_id == user.id
            or await AccessGrants.has_access(
                user_id=user.id,
                resource_type='tool',
                resource_id=tools.id,
                permission='read',
                db=db,
            )
        ):
            write_access = (
                (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL)
                or user.id == tools.user_id
                or await AccessGrants.has_access(
                    user_id=user.id,
                    resource_type='tool',
                    resource_id=tools.id,
                    permission='write',
                    db=db,
                )
            )
            data = tools.model_dump()
            if not write_access:
                # extra='allow' re-admits content from model_dump; source is writer-only
                data.pop('content', None)
            return ToolAccessResponse(**data, write_access=write_access)
        else:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Update Tools By Id


@router.post('/id/{id}/update', response_model=ToolModel | None)
async def update_tools_by_id(
    request: Request,
    id: str,
    form_data: ToolForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await _update_tool(request, id, form_data, user, db)


async def _update_tool(request, id, form_data, user, db, version_id=None):
    """Update an existing tool's source code and metadata."""
    tools = await Tools.get_tool_by_id(id, db=db)
    if not tools:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    # Is the user the original creator, in a group with write access, or an admin
    if (
        tools.user_id != user.id
        and not await AccessGrants.has_access(
            user_id=user.id,
            resource_type='tool',
            resource_id=tools.id,
            permission='write',
            db=db,
        )
        and user.role != 'admin'
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    # Check again under the row lock when committing, in case Production changes meanwhile.
    allow_code_changes = await can_change_tool_code(user, db)
    if form_data.content != tools.content and not allow_code_changes:
        raise HTTPException(401, ERROR_MESSAGES.UNAUTHORIZED)

    try:
        if version_id is None:
            form_data.content = replace_imports(form_data.content)
        tool_module, frontmatter, source_module = await load_tool_module_by_id(id, content=form_data.content)
        form_data.meta.manifest = frontmatter
        form_data.meta.has_user_valves = hasattr(tool_module, 'UserValves')

        specs = get_local_tool_specs(tool_module)

        updated = {
            **form_data.model_dump(exclude={'id', 'access_grants'}),
            'specs': specs,
        }

        tools = await Tools.update_tool_by_id(
            id,
            updated,
            db=db,
            user_id=user.id,
            version_id=version_id,
            module=tool_module,
            allow_code_changes=allow_code_changes,
        )

        if tools:
            set_tool_module_in_cache(request, tools.id, tools.content, tool_module, source_module)
            await publish_event(
                request,
                EVENTS.TOOL_UPDATED,
                actor=user,
                subject_id=tools.id,
                data={'name': tools.name},
            )
            return tools
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error updating tools'),
            )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


# Update Tool Access By Id


class ToolAccessGrantsForm(BaseModel):
    access_grants: list[dict]


@router.post('/id/{id}/access/update', response_model=ToolModel | None)
async def update_tool_access_by_id(
    request: Request,
    id: str,
    form_data: ToolAccessGrantsForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    tools = await Tools.get_tool_by_id(id, db=db)
    if not tools:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        tools.user_id != user.id
        and not await AccessGrants.has_access(
            user_id=user.id,
            resource_type='tool',
            resource_id=tools.id,
            permission='write',
            db=db,
        )
        and user.role != 'admin'
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    form_data.access_grants = await validate_access_grants(
        await Config.get('user.permissions'),
        user.id,
        user.role,
        form_data.access_grants,
        resource_type='tool',
    )

    await AccessGrants.set_access_grants('tool', id, form_data.access_grants, db=db)

    tools = await Tools.get_tool_by_id(id, db=db)
    await publish_event(
        request,
        EVENTS.TOOL_ACCESS_UPDATED,
        actor=user,
        subject_id=id,
        data={'name': tools.name if tools else None},
    )
    return tools


# Delete Tools By Id


@router.delete('/id/{id}/delete', response_model=bool)
async def delete_tools_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    tools = await Tools.get_tool_by_id(id, db=db)
    if not tools:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        tools.user_id != user.id
        and not await AccessGrants.has_access(
            user_id=user.id,
            resource_type='tool',
            resource_id=tools.id,
            permission='write',
            db=db,
        )
        and user.role != 'admin'
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    result = await Tools.delete_tool_by_id(id, db=db)
    if result:
        TOOLS = get_tools_cache(request)
        TOOLS.pop(id, None)
        TOOL_CONTENTS = get_tool_contents_cache(request)
        TOOL_CONTENTS.pop(id, None)
        await publish_event(
            request,
            EVENTS.TOOL_DELETED,
            actor=user,
            subject_id=id,
            data={'name': tools.name},
        )

    return result
