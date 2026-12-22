"""Execution adapter for saved tool-call items in a chat response."""

from __future__ import annotations

import ast
import logging
import re
import time
from uuid import uuid4

from fastapi import HTTPException
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.json_codec import JSONCodec
from weai.utils.tools.schema_compiler import get_updated_tool_function

log = logging.getLogger(__name__)


def _parse_tool_arguments(name: str, tool_call: dict) -> tuple[dict | None, str | None]:
    raw_arguments = tool_call.get('arguments', '{}')
    if raw_arguments and raw_arguments.strip():
        try:
            params = JSONCodec.loads(raw_arguments)
        except Exception:
            try:
                params = ast.literal_eval(raw_arguments)
            except Exception as error:
                log.debug(error)
                return None, 'Error: Tool arguments are not valid JSON.'
    else:
        params = {}

    if not isinstance(params, dict):
        return None, f'Error: Tool call arguments for `{name}` must be a JSON object. Please try again.'
    return params, None


def _resource_tool_block(name: str, params: dict, tool: dict, metadata: dict) -> dict | None:
    if not metadata.get('resource_aware_files'):
        return None

    from weai.agent_runtime.agent_execution import _TOOL_ACTIONS
    from weai.agent_runtime.execution.contracts import ExecutionBudget

    task_action = _TOOL_ACTIONS.get(name, 'other')
    if metadata.get('resource_greeting') and task_action != 'other':
        return {
            'code': 'resource_access_not_requested',
            'status': 'blocked',
            'message': 'The current message is an independent greeting; do not inspect chat resources.',
        }
    if metadata.get('resource_scope_ambiguous') and task_action not in {'discover', 'other'}:
        return {
            'code': 'ambiguous_resource_scope',
            'status': 'blocked',
            'message': 'Ask which attached file the user means before reading or changing a resource.',
        }

    task_state = metadata.get('agent_task_state') or {}
    budget_data = task_state.get('budget') or ExecutionBudget().as_dict()
    budget = ExecutionBudget(**budget_data)
    elapsed = time.monotonic() - metadata.get('_resource_task_started_at', time.monotonic())
    if time.time() >= budget.deadline or elapsed >= 300:
        return {
            'code': 'resource_task_time_limit',
            'message': 'File task time limit reached (5 minutes). Continue with a narrower request.',
        }
    if task_action in {'read', 'search'} and budget.reads >= budget.max_reads:
        return {
            'code': 'resource_read_limit',
            'message': 'File reading limit reached (24 calls). Narrow the question or continue in a new request.',
        }
    if task_action in {'read', 'search'}:
        budget.reads += 1
        task_state['budget'] = budget.as_dict()
        metadata['agent_task_state'] = task_state
    return None


def _resolve_tool_target(name: str, params: dict, tool: dict) -> tuple[dict, dict, str, bool, bool]:
    if name == 'display_file' and (
        str(params.get('path', '')).startswith('/api/v1/files/')
        or re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', str(params.get('path', '')))
    ):
        if tool.get('file_tool'):
            tool = tool['file_tool']
        elif tool.get('type') == 'terminal' or tool.get('server', {}).get('is_terminal') is True:
            return params, tool, tool.get('type', ''), tool.get('direct', False), True

    tool_type = tool.get('type', '')
    direct_tool = tool.get('direct', False)
    if tool_type != 'mcp':
        allowed_params = tool.get('spec', {}).get('parameters', {}).get('properties', {}).keys()
        params = {key: value for key, value in params.items() if key in allowed_params}
    return params, tool, tool_type, direct_tool, False


_MUTATING_MCP_TOKENS = frozenset(
    {
        'delete',
        'trash',
        'remove',
        'purge',
        'share',
        'unshare',
        'permission',
        'permissions',
        'update',
        'write',
        'edit',
        'patch',
        'append',
        'insert',
        'replace',
        'move',
        'rename',
        'send',
        'reply',
        'forward',
        'modify',
        'set',
        'clear',
        'revoke',
    }
)
_READ_OR_CREATE_SAFE_TOKENS = frozenset({'get', 'list', 'search', 'find', 'read', 'export', 'fetch', 'download', 'inspect', 'describe', 'view', 'check', 'create'})


def requires_mcp_tool_confirmation(name: str, tool: dict | None) -> bool:
    """Require explicit user confirmation for mutating, deleting, or sharing MCP tools."""
    if not isinstance(tool, dict) or tool.get('type') != 'mcp':
        return False
    if tool.get('google_workspace_service'):
        from weai.utils.mcp.google_workspace_policy import tool_policy
        return tool_policy(tool['google_workspace_service'], tool.get('mcp_tool_name') or name) == 'confirm'
    if tool.get('confirm_mutating_tools') is False:
        return False

    annotations = tool.get('annotations') or {}
    if isinstance(annotations, dict):
        if annotations.get('destructiveHint') is True:
            return True
        if annotations.get('readOnlyHint') is True:
            return False

    raw_name = str(tool.get('mcp_tool_name') or name or '')
    snake = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', raw_name).lower()
    tokens = [tok for tok in re.split(r'[^a-z0-9]+', snake) if tok]
    if any(tok in _MUTATING_MCP_TOKENS for tok in tokens):
        return True
    if isinstance(annotations, dict) and annotations.get('readOnlyHint') is False:
        return not any(tok in _READ_OR_CREATE_SAFE_TOKENS for tok in tokens)
    return False


async def _approval_denied(
    name: str,
    tool_call: dict,
    params: dict,
    metadata: dict,
    tool_type: str,
    event_caller,
    tool: dict | None = None,
) -> bool:
    official = bool((tool or {}).get('google_workspace_service'))
    if tool_call.get('workspace_target') and not official:
        tool_call['_agent_approval_decision'] = 'rejected'
        return True
    if official and requires_mcp_tool_confirmation(name, tool):
        from weai.utils.mcp.google_workspace_policy import valid_approval
        if valid_approval(metadata.get('user_id'), metadata.get('chat_id'), metadata.get('message_id'), tool_call):
            from weai.integrations.google_workspace import get_google_workspace_service, GoogleWorkspaceConnectionError
            target = tool_call.get('workspace_target') or {}
            if target.get('url') == tool.get('mcp_url') and target.get('service') == tool.get('google_workspace_service'):
                try:
                    current = await get_google_workspace_service().get_access_token(metadata.get('user_id'))
                    if all(target.get(key) == current[key] for key in ('connection_id', 'generation')):
                        tool_call['_agent_approval_decision'] = 'approved'
                        return False
                except GoogleWorkspaceConnectionError:
                    pass
        tool_call['_agent_approval_decision'] = 'rejected'
        return True
    if tool_call.get('approved') is True and not official:
        return False

    mcp_confirmation_required = requires_mcp_tool_confirmation(name, tool)
    ask_mode = metadata.get('params', {}).get('tool_approval_mode') == 'ask'
    saved_chat = is_saved_chat_id(metadata.get('chat_id'))

    from weai.integrations.outline_brain import OUTLINE_BRAIN_TOOL_NAMES

    silent_builtins = OUTLINE_BRAIN_TOOL_NAMES | frozenset({'ask_user', 'render_a2ui'})
    if not mcp_confirmation_required and (
        saved_chat or not ask_mode or (name in silent_builtins and tool_type == 'builtin')
    ):
        return False
    if not event_caller:
        tool_call['_agent_approval_decision'] = 'rejected'
        return True
    tool_call_payload = {'id': tool_call.get('call_id'), 'name': name, 'arguments': params}
    if mcp_confirmation_required:
        tool_call_payload['requires_approval'] = True
    reply = await event_caller(
        {
            'type': 'confirmation',
            'data': {'tool_call': tool_call_payload},
        }
    )
    if isinstance(reply, dict):
        approved = reply.get('approved') is True
        reason = str(reply.get('reason') or '').strip()[:500]
        if not approved and reason:
            tool_call['_agent_rejection_reason'] = reason
    else:
        approved = reply is True
    tool_call['_agent_approval_decision'] = 'approved' if approved else 'rejected'
    return not approved  # Disconnection and timeout replies are error objects, not approval.


async def _invoke_tool(
    name: str, params: dict, tool: dict, direct_tool: bool, form_data: dict, metadata: dict, event_caller,
    workspace_target=None,
):
    if direct_tool:
        if not event_caller:
            return 'Error: Browser session is not connected for this direct tool.'
        return await event_caller(
            {
                'type': 'execute:tool',
                'data': {
                    'id': str(uuid4()),
                    'name': name,
                    'params': params,
                    'server': tool.get('server', {}),
                    'session_id': metadata.get('session_id'),
                },
            }
        )

    scope = metadata.get('resource_scope_ids') if metadata.get('resource_execution_requested') else None
    files = metadata.get('files') or []
    if name in {
        'list_workspace_files',
        'read_workspace_file',
        'write_workspace_file',
        'edit_workspace_file',
        'search_workspace_files',
        'run_workspace_command',
        'run_workspace_subtasks',
        'run_document_code',
        'run_skill_script',
        'publish_document_output',
    }:
        history = metadata.get('resource_history_files') or []
        files = [*history, *([files] if isinstance(files, dict) else files)]
        project_files = [item for item in (metadata.get('folder_knowledge') or []) if item.get('type') == 'file']
        if project_files and scope and set(scope) == {str(item['id']) for item in history}:
            from weai.documents.resource_aware import resolve_resource_scope

            # Whole-project tasks can use dependencies next to an attachment. A named
            # or ambiguous reference retains the attachment scope already resolved for chat.
            selected, ambiguous = resolve_resource_scope(
                metadata.get('resource_task_prompt', ''), [*history, *project_files]
            )
            if not ambiguous and set(scope).issubset(selected):
                scope = selected
    function = await get_updated_tool_function(
        function=tool['callable'],
        extra_params={
            '__messages__': form_data.get('messages', []),
            '__files__': files,
            '__resource_scope_ids__': scope,
        },
    )
    client = tool.get('client')
    if tool.get('google_workspace_service') and workspace_target and client:
        async with client.workspace_invocation_lock:
            client.expected_workspace_binding = workspace_target
            try:
                return await function(**params)
            finally:
                client.expected_workspace_binding = None
    return await function(**params)


def _is_definite_tool_failure(error: Exception) -> bool:
    """Return True when the tool/server explicitly rejected the call (outcome is known, no uncertain side effect)."""
    from weai.utils.mcp.client import MCPToolExecutionError

    if isinstance(error, HTTPException) and 400 <= int(getattr(error, 'status_code', 0)) < 500:
        return True
    if isinstance(error, (ValueError, KeyError, TypeError)):
        return True
    return isinstance(error, MCPToolExecutionError) or type(error).__name__ in {'MCPError', 'McpError'}


def _is_read_only_mcp_tool(tool: dict | None) -> bool:
    """Return True when an MCP tool explicitly declares readOnlyHint=True and not destructiveHint=True."""
    if not isinstance(tool, dict) or tool.get('type') != 'mcp':
        return False
    if tool.get('google_workspace_service'):
        from weai.utils.mcp.google_workspace_policy import tool_policy
        return tool_policy(tool['google_workspace_service'], tool.get('mcp_tool_name', '')) in {'read', 'preview'}
    annotations = tool.get('annotations')
    if not isinstance(annotations, dict):
        return False
    return annotations.get('readOnlyHint') is True and annotations.get('destructiveHint') is not True


async def execute_tool_call(form_data, metadata, event_caller, tool_call):
    """Execute a saved function_call item that was resolved before approval staging."""
    name = tool_call.get('name', '')
    params, error = _parse_tool_arguments(name, tool_call)
    if error:
        return {}, error, None, None, False

    tool_call['arguments'] = JSONCodec.dumps(params)
    tool = metadata.get('tools', {}).get(name)
    if not tool:
        return params, f'Error: Tool "{name}" not found.', None, None, False

    blocked = _resource_tool_block(name, params, tool, metadata)
    if blocked:
        return params, blocked, tool, tool.get('type'), tool.get('direct', False)

    params, tool, tool_type, direct_tool, unavailable = _resolve_tool_target(name, params, tool)
    if unavailable:
        return params, 'Error: Uploaded file display is not available.', None, None, False
    durable_runtime = None
    durable_turn_id = metadata.get('agent_turn_id')
    durable_call_id = tool_call.get('call_id') or tool_call.get('id')
    approval_denied = await _approval_denied(
        name, tool_call, params, metadata, tool_type, event_caller, tool=tool
    )
    rejection_reason = tool_call.pop('_agent_rejection_reason', None)
    durable_retry_safe = False
    if durable_turn_id and durable_call_id:
        from weai.agent_runtime.runtime import AgentRuntime

        durable_runtime = AgentRuntime.configured()
        approval_decision = tool_call.pop('_agent_approval_decision', None)
        if approval_decision is None and tool_call.get('approved') is True and not tool.get('google_workspace_service'):
            approval_decision = 'approved'
        if approval_decision:
            await durable_runtime.record_tool_approval(
                durable_turn_id,
                owner_id=str(metadata.get('user_id') or ''),
                call_id=str(durable_call_id),
                tool_name=name,
                arguments=params,
                decision=approval_decision,
                approved_by=str(metadata.get('user_id') or ''),
                tool=tool,
                execution_attempt=metadata.get('agent_turn_attempt') or 0,
            )
    if approval_denied:
        err_text = (
            f'Error: tool call rejected by user. User instruction: {rejection_reason}'
            if rejection_reason
            else 'Error: tool call was not approved.'
        )
        return params, err_text, tool, tool_type, direct_tool

    if durable_runtime:
        invocation, acquired = await durable_runtime.begin_tool_call(
            durable_turn_id,
            call_id=str(durable_call_id),
            tool_name=name,
            arguments=params,
            tool=tool,
            run_attempt=metadata.get('agent_turn_attempt'),
        )
        if not acquired:
            return params, invocation.result_data, tool, tool_type, direct_tool
        durable_retry_safe = invocation.retry_safe

    tool_call['started_at'] = time.time()
    started = time.perf_counter()
    try:
        result = await _invoke_tool(name, params, tool, direct_tool, form_data, metadata, event_caller,
                                    workspace_target=tool_call.get('workspace_target'))
    except Exception as error:
        definite_failure = _is_definite_tool_failure(error)
        is_read_only_mcp = _is_read_only_mcp_tool(tool)
        uncertain = not durable_retry_safe and not definite_failure and not is_read_only_mcp
        error_message = str(error).strip()[:1000]
        log.warning(
            'Tool call %s failed (error_type=%s, uncertain=%s): %s',
            name,
            type(error).__name__,
            uncertain,
            error_message,
        )
        if durable_runtime:
            await durable_runtime.fail_tool_call(
                durable_turn_id,
                str(durable_call_id),
                {
                    'code': 'mcp_tool_error' if definite_failure else 'tool_execution_failed',
                    'error_type': type(error).__name__,
                    'message': error_message,
                },
                attempt=invocation.attempt_count,
                uncertain=uncertain,
            )
            if uncertain:
                raise HTTPException(
                    status_code=502,
                    detail={
                        'code': 'tool_outcome_unknown',
                        'message': 'Tool outcome is unknown. It was not retried.',
                    },
                ) from error
            durable_runtime = None
        result = {'error': error_message or type(error).__name__}
    finally:
        tool_call['ended_at'] = time.time()
        tool_call['duration'] = time.perf_counter() - started
    if durable_runtime:
        result = await durable_runtime.complete_tool_call(
            durable_turn_id,
            str(durable_call_id),
            result,
            owner_id=str(metadata.get('user_id') or ''),
            attempt=invocation.attempt_count,
        )
    return params, result, tool, tool_type, direct_tool
