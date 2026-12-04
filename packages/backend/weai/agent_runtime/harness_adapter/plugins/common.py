"""Tool execution context and revision-action restrictions for WeAI plugins."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from harness.seams.tools import ToolExecutionContext

_FORBIDDEN_REVISION_ACTIONS: frozenset[str] = frozenset(
    {
        'commit_preview',
        'commit_document',
        'rollback_document',
        'prepare_rollback_preview',
        'approve_preview',
        'reject_preview',
        'revision.commit',
        'revision.rollback',
        'revision.approve',
    }
)


def _principal_to_user_dict(ctx: ToolExecutionContext) -> dict[str, Any]:
    roles = ctx.principal.roles
    role = roles[0] if roles else 'user'
    return {
        'id': ctx.principal.user_id,
        'role': role,
        'roles': list(roles),
        'group_ids': list(ctx.principal.group_ids),
        **dict(ctx.principal.metadata),
    }


def _wrap_weai_tool(fn_loader: Callable[[], Callable[..., Awaitable[Any]]]) -> Any:
    async def _handler(arguments: Mapping[str, Any], exec_ctx: ToolExecutionContext) -> Any:
        fn = fn_loader()
        kwargs = dict(arguments)
        sig = inspect.signature(fn)
        has_var_keyword = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        user_dict = _principal_to_user_dict(exec_ctx)
        meta = dict(exec_ctx.metadata)
        context_params = {
            '__user__': user_dict,
            '__chat_id__': meta.get('chat_id'),
            '__files__': meta.get('files'),
            '__resource_scope_ids__': meta.get('resource_scope_ids'),
            '__metadata__': meta,
            '__model__': meta.get('model'),
            '__event_emitter__': meta.get('event_emitter'),
        }
        for key, value in context_params.items():
            if (key in sig.parameters or has_var_keyword) and key not in kwargs:
                kwargs[key] = value
        return await fn(**kwargs)

    return _handler
