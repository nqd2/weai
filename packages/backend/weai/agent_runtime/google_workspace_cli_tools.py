"""Service-scoped Google Workspace CLI tools and bundled skill reader for AgentRuntime."""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import HTTPException

from weai.integrations.google_workspace import (
    CLI_SERVICE_NAMES,
    GOOGLE_WORKSPACE_CLI_SERVICES,
    GoogleWorkspaceConnectionError,
    active_scope_profile,
    configured_cli_service,
    get_google_workspace_service,
    granted_scopes_cover_cli,
)
from weai.utils.mcp.google_workspace_policy import (
    UNATTENDED_BLOCKED_GMAIL_COMMANDS,
    cli_tool_policy,
)

from .sandbox import SandboxClient
from .tools.sandbox_sync import _sync_workspace_context

log = logging.getLogger(__name__)

GOOGLE_WORKSPACE_SKILL_ROOT = Path(__file__).parent / 'skills' / 'google_workspace'
GOOGLE_WORKSPACE_READONLY_TOOL_NAMES = frozenset(f'{cli}_readonly' for cli in CLI_SERVICE_NAMES)
GOOGLE_WORKSPACE_MUTATE_TOOL_NAMES = frozenset(f'{cli}_mutate' for cli in CLI_SERVICE_NAMES)
GOOGLE_WORKSPACE_CLI_TOOL_NAMES = GOOGLE_WORKSPACE_READONLY_TOOL_NAMES | GOOGLE_WORKSPACE_MUTATE_TOOL_NAMES


async def authorize_cli_service(user_id: str, cli: str) -> Any:
    """Verify current user principal, service enablement, and RBAC grant on every invocation."""
    from weai.models.groups import Groups
    from weai.models.users import Users
    from weai.utils.access_control import has_connection_access

    user = await Users.get_user_by_id(user_id)
    if user is None or user.role not in {'user', 'admin'}:
        raise HTTPException(403, {'code': 'workspace_access_revoked', 'message': 'Workspace actor is no longer approved.'})

    connection = await configured_cli_service(cli)
    if not connection or not (connection.get('config') or {}).get('enable'):
        raise HTTPException(403, {'code': 'workspace_service_disabled', 'message': f'{cli} integration is disabled.'})

    group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    if not await has_connection_access(user, connection, user_group_ids=group_ids):
        raise HTTPException(403, {'code': 'workspace_access_revoked', 'message': f'Access denied to {cli} integration.'})
    return user


def _looks_like_auth_expired(result: dict) -> bool:
    if result.get('exit_code', 0) == 0:
        return False
    combined = f"{result.get('stderr', '')}\n{result.get('stdout', '')}".lower()
    return '401' in combined or 'invalid credentials' in combined or 'unauthenticated' in combined


def _truncate_cli_streams(result: dict, metadata: dict | None) -> dict:
    budget = int((metadata or {}).get('resource_file_context_char_budget') or 24_000)
    stream_limit = max(2_000, min(12_000, budget // 2))
    for stream in ('stdout', 'stderr'):
        text = result.get(stream, '')
        if isinstance(text, str) and len(text) > stream_limit:
            half = stream_limit // 2
            result[stream] = text[:half] + '\n... output truncated ...\n' + text[-half:]
            result[f'{stream}_truncated'] = True
    return result


async def _execute_google_cli(
    cli: str,
    namespace: str,
    command: str,
    args: list[str] | None,
    timeout_seconds: int,
    *,
    __user__: dict | None = None,
    __files__: list[dict] | None = None,
    __chat_id__: str | None = None,
    __resource_scope_ids__: list[str] | None = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    if not __user__ or not __user__.get('id'):
        raise HTTPException(401, 'User context unavailable')

    user_id = str(__user__['id'])
    clean_command = (command or '').strip()
    clean_args = [str(item) for item in (args or [])]
    timeout = max(1, min(180, int(timeout_seconds or (45 if namespace == 'readonly' else 60))))

    policy = cli_tool_policy(cli, namespace, clean_command)
    if policy == 'blocked':
        raise HTTPException(
            403,
            {
                'code': 'unsupported_workspace_cli_command',
                'message': f'Command "{namespace} {clean_command}" is not allowed for {cli}.',
            },
        )

    unattended = bool((__metadata__ or {}).get('unattended'))
    if unattended and namespace == 'mutate':
        if cli == 'gmail' and clean_command in UNATTENDED_BLOCKED_GMAIL_COMMANDS:
            raise HTTPException(
                403,
                {
                    'code': 'unattended_outbound_blocked',
                    'message': 'Outbound Gmail send/reply/forward is hard-blocked in unattended mode. Use create-draft instead.',
                },
            )
        raise HTTPException(
            403,
            {
                'code': 'unattended_mutate_blocked',
                'message': 'Mutating Google Workspace actions require interactive user approval.',
            },
        )

    await authorize_cli_service(user_id, cli)
    token_service = get_google_workspace_service()
    try:
        grant = await token_service.get_access_token(user_id)
    except GoogleWorkspaceConnectionError as exc:
        raise HTTPException(exc.status_code, {'code': exc.code, 'message': exc.message}) from exc

    profile = await active_scope_profile()
    if not granted_scopes_cover_cli(grant.get('scopes') or [], cli, profile=profile):
        raise HTTPException(
            403,
            {
                'code': 'scope_mismatch',
                'message': f'Reconnect Google Workspace to grant scopes required for {cli}.',
            },
        )

    if __workspace_target__:
        expected_url = GOOGLE_WORKSPACE_CLI_SERVICES[cli]['target_url']
        if (
            __workspace_target__.get('url') != expected_url
            or __workspace_target__.get('connection_id') != grant.get('connection_id')
            or __workspace_target__.get('generation') != grant.get('generation')
        ):
            raise HTTPException(
                409,
                {
                    'code': 'workspace_binding_changed',
                    'message': 'Google Workspace connection changed after approval; regenerate the request.',
                },
            )

    client = SandboxClient()
    workspace_id, input_revisions, inputs = await _sync_workspace_context(
        client,
        __user__,
        __files__,
        __chat_id__,
        __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    payload = {
        'workspace_id': workspace_id,
        'service': cli,
        'namespace': namespace,
        'command': clean_command,
        'args': clean_args,
        'timeout_seconds': timeout,
        'unattended': unattended,
        'inputs': inputs,
        'input_revisions': input_revisions,
    }
    result = await client.run_google_cli(payload, access_token=grant['access_token'])
    if namespace == 'readonly' and _looks_like_auth_expired(result):
        try:
            refreshed = await token_service.get_access_token(user_id, force_refresh=True)
            result = await client.run_google_cli(payload, access_token=refreshed['access_token'])
        except GoogleWorkspaceConnectionError as exc:
            raise HTTPException(exc.status_code, {'code': exc.code, 'message': exc.message}) from exc

    result = _truncate_cli_streams(dict(result), __metadata__)
    result['service'] = cli
    result['namespace'] = namespace
    result['command'] = clean_command
    return result


# --- 10 Service-Scoped Google Workspace CLI Tools ---

async def gdrive_readonly(
    command: str,
    args: list[str] | None = None,
    timeout_seconds: int = 45,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a read-only Google Drive command (ls, search, info, url, download, export, tree, permissions, list-comments, etc.). Read the 'gdrive' skill via read_google_workspace_skill first if unsure of flags."""
    return await _execute_google_cli(
        'gdrive', 'readonly', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gdrive_mutate(
    command: str,
    args: list[str] | None = None,
    summary: str = '',
    timeout_seconds: int = 60,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a mutating Google Drive command (upload, update, mkdir, cp, mv, rename, share, trash, add-comment, batch, etc.). Always requires user approval. Provide a clear human-readable summary."""
    _ = summary
    return await _execute_google_cli(
        'gdrive', 'mutate', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gdocs_readonly(
    command: str,
    args: list[str] | None = None,
    timeout_seconds: int = 45,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a read-only Google Docs command (read, info, structure, dump-body, list-tabs, list-comments, list-images, export, get-url, toc, etc.). Read the 'gdocs' skill via read_google_workspace_skill first for syntax."""
    return await _execute_google_cli(
        'gdocs', 'readonly', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gdocs_mutate(
    command: str,
    args: list[str] | None = None,
    summary: str = '',
    timeout_seconds: int = 60,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a mutating Google Docs command (create, sed, batch, import-md, sync, append, format-text, update-table, create-tab, add-comment, etc.). Always requires user approval. Provide a clear summary."""
    _ = summary
    return await _execute_google_cli(
        'gdocs', 'mutate', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gsheets_readonly(
    command: str,
    args: list[str] | None = None,
    timeout_seconds: int = 45,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a read-only Google Sheets command (read, read-all, read-links, info, list, list-sheets, inspect-cell, export, export-chart, etc.). Read the 'gsheets' skill via read_google_workspace_skill first for syntax."""
    return await _execute_google_cli(
        'gsheets', 'readonly', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gsheets_mutate(
    command: str,
    args: list[str] | None = None,
    summary: str = '',
    timeout_seconds: int = 60,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a mutating Google Sheets command (write, append, create, format, formula-fill, add-chart, pivot, batch, import-csv, add-sheet, etc.). Always requires user approval. Provide a clear summary."""
    _ = summary
    return await _execute_google_cli(
        'gsheets', 'mutate', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gslides_readonly(
    command: str,
    args: list[str] | None = None,
    timeout_seconds: int = 45,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a read-only Google Slides command (read, read-all, info, list-slides, list-elements, get-page, get-notes, export, export-thumbnail, extract-images). Read the 'gslides' skill via read_google_workspace_skill first."""
    return await _execute_google_cli(
        'gslides', 'readonly', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gslides_mutate(
    command: str,
    args: list[str] | None = None,
    summary: str = '',
    timeout_seconds: int = 60,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a mutating Google Slides command (create, batch, add-slide, add-textbox, update-text, add-table, set-notes, insert-image-from-file, etc.). Always requires user approval. Provide a clear summary."""
    _ = summary
    return await _execute_google_cli(
        'gslides', 'mutate', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gmail_readonly(
    command: str,
    args: list[str] | None = None,
    timeout_seconds: int = 45,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a read-only Gmail command (search, read, get, threads, get-thread, drafts, get-draft, labels, list-reactions, get-vacation, download-attachment, etc.). Read the 'gmail' skill via read_google_workspace_skill first."""
    return await _execute_google_cli(
        'gmail', 'readonly', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def gmail_mutate(
    command: str,
    args: list[str] | None = None,
    summary: str = '',
    timeout_seconds: int = 60,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __workspace_target__: dict | None = None,
) -> dict:
    """Run a mutating Gmail command (create-draft, update-draft, send, reply, forward, send-with-attachment, send-draft, add-label, archive, mark-read, trash, etc.). Always requires user approval; confirm recipient, subject, and body in summary."""
    _ = summary
    return await _execute_google_cli(
        'gmail', 'mutate', command, args, timeout_seconds,
        __user__=__user__, __files__=__files__, __chat_id__=__chat_id__,
        __resource_scope_ids__=__resource_scope_ids__, __metadata__=__metadata__,
        __workspace_target__=__workspace_target__,
    )


async def read_google_workspace_skill(
    service: str,
    path: str = 'SKILL.md',
    offset: int = 0,
    limit: int = 6000,
    __user__: dict = None,
) -> dict:
    """Read bundled Google Workspace CLI instructions or reference Markdown files (services: gdrive, gdocs, gsheets, gslides, gmail) in bounded sections."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    if service not in CLI_SERVICE_NAMES or offset < 0 or not 1 <= limit <= 20_000:
        return {'error': 'Invalid service or range'}
    relative = PurePosixPath(path)
    if relative.is_absolute() or '..' in relative.parts or '\\' in path or relative.suffix.lower() != '.md':
        return {'error': 'Only skill Markdown files may be read'}
    root = GOOGLE_WORKSPACE_SKILL_ROOT / service
    target = root.joinpath(*relative.parts)
    if not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        return {'error': 'Skill file not found'}
    content = target.read_text(encoding='utf-8')
    end = min(offset + limit, len(content))
    references_dir = root / 'references'
    available_references = (
        sorted(f'references/{p.name}' for p in references_dir.glob('*.md'))
        if references_dir.is_dir()
        else []
    )
    return {
        'service': service,
        'path': path,
        'offset': offset,
        'next_offset': end if end < len(content) else None,
        'total_characters': len(content),
        'available_references': available_references,
        'text': content[offset:end],
    }


CLI_TOOL_HANDLERS = {
    'gdrive': (gdrive_readonly, gdrive_mutate),
    'gdocs': (gdocs_readonly, gdocs_mutate),
    'gsheets': (gsheets_readonly, gsheets_mutate),
    'gslides': (gslides_readonly, gslides_mutate),
    'gmail': (gmail_readonly, gmail_mutate),
}


async def build_google_workspace_cli_tools(cli: str, extra_params: dict) -> dict[str, dict]:
    """Build WeAI tool registry entries for one enabled Google Workspace CLI service."""
    from weai.utils.tools.aggregator import get_async_tool_function_and_apply_extra_params
    from weai.utils.tools.schema_compiler import get_builtin_tool_spec

    meta = GOOGLE_WORKSPACE_CLI_SERVICES[cli]
    ro_fn, mut_fn = CLI_TOOL_HANDLERS[cli]
    entries: dict[str, dict] = {}
    for namespace, fn in (('readonly', ro_fn), ('mutate', mut_fn)):
        spec = get_builtin_tool_spec(fn)
        wrapped = await get_async_tool_function_and_apply_extra_params(fn, extra_params)
        entries[spec['name']] = {
            'spec': spec,
            'callable': wrapped,
            'type': 'gworkspace',
            'direct': False,
            'google_workspace_service': meta['service'],
            'google_workspace_cli': cli,
            'google_workspace_namespace': namespace,
            'mcp_url': meta['target_url'],
            'annotations': {
                'readOnlyHint': namespace == 'readonly',
                'destructiveHint': namespace == 'mutate',
            },
        }
    return entries


async def build_google_workspace_skill_tool(extra_params: dict) -> dict[str, dict]:
    from weai.utils.tools.aggregator import get_async_tool_function_and_apply_extra_params
    from weai.utils.tools.schema_compiler import get_builtin_tool_spec

    spec = get_builtin_tool_spec(read_google_workspace_skill)
    wrapped = await get_async_tool_function_and_apply_extra_params(read_google_workspace_skill, extra_params)
    return {
        spec['name']: {
            'spec': spec,
            'callable': wrapped,
            'type': 'builtin',
            'direct': False,
            'annotations': {'readOnlyHint': True, 'destructiveHint': False},
        }
    }
