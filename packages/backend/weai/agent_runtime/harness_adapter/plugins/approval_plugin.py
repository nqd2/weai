"""Agent approval and interactive user input."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from harness.plugins.tool_guard.config import ToolApprovalRequiredError
from harness.plugins.tool_guard.service import GuardedToolService
from harness.seams.approval import (
    APPROVAL_SERVICE,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResolution,
    ApprovalService,
)
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE

from weai.utils.ask_user import ASK_USER_NAME, normalize_ask_user_request

from ...repository import AgentRepository
from .common import _FORBIDDEN_REVISION_ACTIONS

if TYPE_CHECKING:
    from harness.kernel.context import Context


class UserInputRequiredError(RuntimeError):
    """Raised when ask_user requires interactive principal input and pauses the run."""

    pause_state: str = 'waiting_user_input'

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__(request.reason or 'Interactive user input required')
        self.request = request


@dataclass(frozen=True, slots=True)
class WeAIApprovalConfig:
    """Configuration for WeAIApprovalPlugin."""

    fail_closed: bool = True
    repository: AgentRepository | None = None
    approval_handler: Callable[[ApprovalRequest], Awaitable[ApprovalResolution] | ApprovalResolution] | None = None
    ask_user_handler: Callable[[ApprovalRequest, dict[str, Any]], Awaitable[ApprovalResolution]] | None = None
    pause_fn: Callable[[str, str, list[dict[str, Any]], dict[str, Any], dict[str, Any]], Awaitable[None]] | None = None


_READONLY_PREFIXES = ('list_', 'read_', 'search_', 'inspect_', 'get_', 'export_')


class WeAIApprovalService(ApprovalService):
    """Bridges APPROVAL_SERVICE to WeAI pause_for_tool_approval / record_tool_approval / ask_user."""

    def __init__(self, config: WeAIApprovalConfig) -> None:
        self._config = config

    async def evaluate(self, request: ApprovalRequest) -> ApprovalDecision:
        """Fail-closed evaluation; strictly rejects document Revision Service commit/rollback actions."""
        action = (request.tool_name or request.action or '').strip()
        if action in _FORBIDDEN_REVISION_ACTIONS:
            return ApprovalDecision(
                decision='deny',
                reason=f'Document commit/rollback action {action!r} is reserved for RevisionService.',
            )
        if action == ASK_USER_NAME:
            return ApprovalDecision(decision='ask', reason='User input requested via ask_user')
        if action == 'render_a2ui' or action.endswith('_readonly') or action.startswith(_READONLY_PREFIXES):
            return ApprovalDecision(decision='allow', reason='Read-only action allowed')
        if self._config.fail_closed:
            return ApprovalDecision(decision='ask', reason=f'Action {action!r} requires explicit principal approval')
        return ApprovalDecision(decision='ask', reason=f'Action {action!r} requires approval')

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Bridge approval or ask_user pause/record lifecycle without touching RevisionService."""
        action = (request.tool_name or request.action or '').strip()
        if action in _FORBIDDEN_REVISION_ACTIONS:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=False,
                approver_id='system:revision_boundary',
                reason='Document commit/rollback cannot be approved by AgentRuntime.',
            )

        if action == ASK_USER_NAME:
            normalized = normalize_ask_user_request(dict(request.arguments))
            if self._config.ask_user_handler is not None:
                return await self._config.ask_user_handler(request, normalized)
            raise UserInputRequiredError(request)

        if self._config.approval_handler is not None:
            res = self._config.approval_handler(request)
            resolution = await res if inspect.isawaitable(res) else res
            await self._persist_decision(request, resolution)
            return resolution

        if self._config.pause_fn is not None:
            call_id = request.request_id.split(':', 1)[-1]
            await self._config.pause_fn(
                request.session_id,
                request.run_id,
                [
                    {
                        'type': 'function_call',
                        'id': call_id,
                        'call_id': call_id,
                        'name': action,
                        'arguments': dict(request.arguments),
                        'status': 'pending',
                    }
                ],
                {},
                {'user_id': request.owner_id, 'session_id': request.session_id},
            )
        raise ToolApprovalRequiredError(request)

    async def _persist_decision(self, request: ApprovalRequest, resolution: ApprovalResolution) -> None:
        if self._config.repository is None:
            return
        call_id = request.request_id.split(':', 1)[-1]
        decision = 'approved' if resolution.approved else 'rejected'
        try:
            await self._config.repository.record_tool_approval(
                request.run_id,
                owner_id=request.owner_id,
                call_id=call_id,
                tool_name=request.tool_name or request.action,
                arguments=dict(request.arguments),
                decision=decision,
                approved_by=resolution.approver_id or request.owner_id,
            )
        except HTTPException:
            # Run may be managed by harness StorageService rather than legacy AgentRepository turn rows.
            return


def _resolve_approval_config(
    config: Any,
    repository: AgentRepository | None,
    default: WeAIApprovalConfig | None = None,
) -> WeAIApprovalConfig:
    if isinstance(config, WeAIApprovalConfig):
        return config
    base: dict[str, Any] = (
        {
            'fail_closed': default.fail_closed,
            'repository': default.repository,
            'approval_handler': default.approval_handler,
            'ask_user_handler': default.ask_user_handler,
            'pause_fn': default.pause_fn,
        }
        if default is not None
        else {}
    )
    if isinstance(config, Mapping):
        base.update(config)
    elif config is not None:
        raise TypeError(f'Unsupported WeAIApprovalPlugin config: {type(config).__name__}')
    if base.get('repository') is None and repository is not None:
        base['repository'] = repository
    return WeAIApprovalConfig(
        fail_closed=bool(base.get('fail_closed', True)),
        repository=base.get('repository'),
        approval_handler=base.get('approval_handler'),
        ask_user_handler=base.get('ask_user_handler'),
        pause_fn=base.get('pause_fn'),
    )


class WeAIApprovalPlugin:
    """Plugin providing APPROVAL_SERVICE bridged to WeAI tool approval and ask_user."""

    name: str = 'weai-approval-bridge'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (STORAGE_SERVICE,)
    config_schema: type[Any] | None = None

    def __init__(self, config: WeAIApprovalConfig | None = None) -> None:
        self._default_config = config

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Provide WeAIApprovalService under APPROVAL_SERVICE and enforce fail-closed tool/guard."""
        storage = ctx.try_get(STORAGE_SERVICE)
        repo = getattr(storage, 'repository', None) if storage is not None else None
        resolved = _resolve_approval_config(config, repo, self._default_config)
        service = WeAIApprovalService(resolved)
        ctx.provide(APPROVAL_SERVICE, service)

        async def _guard(payload: Mapping[str, Any]) -> ApprovalDecision | None:
            exec_ctx = payload.get('ctx')
            tool_name = str(payload.get('tool_name', ''))
            args = payload.get('arguments') or {}
            if tool_name in _FORBIDDEN_REVISION_ACTIONS:
                return ApprovalDecision(decision='deny', reason='Revision Service actions are not agent tools')
            if isinstance(ctx.try_get(TOOL_SERVICE), GuardedToolService):
                # Let ToolGuardLedgerPlugin evaluate allow/ask/deny patterns and mode rules.
                return None
            defn = payload.get('definition')
            if defn is not None and getattr(defn, 'read_only', False) and not getattr(defn, 'requires_approval', False):
                return ApprovalDecision(decision='allow', reason='Read-only tool allowed')
            req = ApprovalRequest(
                request_id=f'{getattr(exec_ctx, "run_id", "")}:{getattr(exec_ctx, "call_id", "")}',
                run_id=str(getattr(exec_ctx, 'run_id', '')),
                session_id=str(getattr(exec_ctx, 'session_id', '')),
                owner_id=str(getattr(getattr(exec_ctx, 'principal', None), 'user_id', '')),
                action=tool_name,
                tool_name=tool_name,
                arguments=dict(args) if isinstance(args, Mapping) else {},
            )
            return await service.evaluate(req)

        ctx.events.on('tool/guard', _guard, priority=10)


assert isinstance(WeAIApprovalService(WeAIApprovalConfig()), ApprovalService)
