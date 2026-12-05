"""Declarative glob policy evaluator, resolution coercion, and GuardedApprovalService."""

from __future__ import annotations

import fnmatch
import inspect
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from harness.plugins.tool_guard.config import ApprovalHandler, PermissionMode, ToolGuardConfig
from harness.seams.approval import ApprovalDecision, ApprovalRequest, ApprovalResolution, ApprovalService
from harness.seams.tools import ToolDefinition, ToolExecutionContext

_UNSET: Any = object()


def _merge_patterns(existing: tuple[str, ...], additions: Sequence[str]) -> tuple[str, ...]:
    merged = list(existing)
    for pat in additions:
        item = str(pat)
        if item not in merged:
            merged.append(item)
    return tuple(merged)


def match_targets(tool_name: str, arguments: Mapping[str, Any]) -> tuple[str, ...]:
    """Build candidate glob targets from tool_name and command/path/url arguments."""
    targets = [tool_name]
    for key in ('command', 'path', 'url'):
        val = arguments.get(key)
        if isinstance(val, str) and val:
            targets.append(f'{tool_name}:{val}')
    return tuple(targets)


def matches_any_rule(tool_name: str, arguments: Mapping[str, Any], patterns: tuple[str, ...]) -> str | None:
    """Return the first matching glob pattern or None."""
    targets = match_targets(tool_name, arguments)
    for pat in patterns:
        for target in targets:
            if fnmatch.fnmatchcase(target, pat):
                return pat
    return None


def evaluate_mode_default(
    config: ToolGuardConfig,
    tool_name: str,
    definition: ToolDefinition | None,
) -> ApprovalDecision:
    """Evaluate fallback approval decision from permission mode and tool metadata."""
    read_only = definition.read_only if definition is not None else False
    requires_approval = definition.requires_approval if definition is not None else True

    if config.mode == 'full':
        return ApprovalDecision(decision='allow', reason='Allowed in full mode')
    if config.mode == 'plan':
        if read_only and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Read-only tool allowed in plan mode')
        return ApprovalDecision(decision='deny', reason=f'Tool {tool_name!r} is blocked in plan mode')
    if config.mode == 'auto-edit':
        if read_only and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Read-only tool allowed in auto-edit mode')
        if tool_name in config.auto_edit_tools and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Edit tool allowed in auto-edit mode')
        return ApprovalDecision(decision='ask', reason=f'Tool {tool_name!r} requires approval in auto-edit mode')

    if read_only and not requires_approval:
        return ApprovalDecision(decision='allow', reason='Read-only tool allowed in ask mode')
    return ApprovalDecision(decision='ask', reason=f'Tool {tool_name!r} requires approval in ask mode')


def evaluate_policy(
    config: ToolGuardConfig,
    tool_name: str,
    arguments: Mapping[str, Any],
    definition: ToolDefinition | None,
) -> ApprovalDecision:
    """Evaluate deny > ask > allow pattern precedence, falling back to mode defaults."""
    deny_hit = matches_any_rule(tool_name, arguments, config.deny_patterns)
    if deny_hit is not None:
        return ApprovalDecision(decision='deny', reason=f'Matched deny rule {deny_hit!r}')

    ask_hit = matches_any_rule(tool_name, arguments, config.ask_patterns)
    if ask_hit is not None:
        return ApprovalDecision(decision='ask', reason=f'Matched ask rule {ask_hit!r}')

    allow_hit = matches_any_rule(tool_name, arguments, config.allow_patterns)
    if allow_hit is not None:
        return ApprovalDecision(decision='allow', reason=f'Matched allow rule {allow_hit!r}')

    return evaluate_mode_default(config, tool_name, definition)


def coerce_resolution(call_id: str, raw: Any, default_approver: str) -> ApprovalResolution | None:
    """Coerce a pre-supplied approval value (ApprovalResolution, bool, or mapping)."""
    if isinstance(raw, ApprovalResolution):
        return raw
    if isinstance(raw, bool):
        return ApprovalResolution(
            request_id=call_id,
            approved=raw,
            approver_id=default_approver,
            reason='Pre-resolved boolean approval',
        )
    if isinstance(raw, Mapping):
        return ApprovalResolution(
            request_id=str(raw.get('request_id', call_id)),
            approved=bool(raw.get('approved', False)),
            approver_id=str(raw.get('approver_id', '')),
            reason=str(raw.get('reason', '')),
        )
    return None


def extract_pre_resolution(ctx: ToolExecutionContext, default_approver: str) -> ApprovalResolution | None:
    """Extract an ApprovalResolution matching ctx.call_id from execution metadata."""
    single = ctx.metadata.get('approval_resolution')
    if single is not None:
        return coerce_resolution(ctx.call_id, single, default_approver)
    mapping = ctx.metadata.get('approval_resolutions') or ctx.metadata.get('approvals')
    if isinstance(mapping, Mapping) and ctx.call_id in mapping:
        return coerce_resolution(ctx.call_id, mapping[ctx.call_id], default_approver)
    return None


class GuardedApprovalService:
    """Fail-closed ApprovalService implementing declarative mode and pattern rules."""

    def __init__(self, config: ToolGuardConfig) -> None:
        self._config = config

    @property
    def config(self) -> ToolGuardConfig:
        """Return the current immutable ToolGuardConfig policy snapshot."""
        return self._config

    def set_permission_mode(self, mode: PermissionMode) -> ToolGuardConfig:
        """Update the active permission mode and return the updated config."""
        self._config = replace(self._config, mode=mode)
        return self._config

    def update_policy(
        self,
        *,
        mode: PermissionMode | None = None,
        allow_patterns: Sequence[str] | None = None,
        ask_patterns: Sequence[str] | None = None,
        deny_patterns: Sequence[str] | None = None,
        add_allow: Sequence[str] = (),
        add_ask: Sequence[str] = (),
        add_deny: Sequence[str] = (),
        approval_handler: ApprovalHandler | None = _UNSET,
    ) -> ToolGuardConfig:
        """Update mode, pattern lists, or approval handler and return the updated config."""
        cfg = self._config
        next_allow = tuple(str(p) for p in allow_patterns) if allow_patterns is not None else cfg.allow_patterns
        next_ask = tuple(str(p) for p in ask_patterns) if ask_patterns is not None else cfg.ask_patterns
        next_deny = tuple(str(p) for p in deny_patterns) if deny_patterns is not None else cfg.deny_patterns
        if add_allow:
            next_allow = _merge_patterns(next_allow, add_allow)
        if add_ask:
            next_ask = _merge_patterns(next_ask, add_ask)
        if add_deny:
            next_deny = _merge_patterns(next_deny, add_deny)
        next_handler = cfg.approval_handler if approval_handler is _UNSET else approval_handler
        self._config = replace(
            cfg,
            mode=cfg.mode if mode is None else mode,
            allow_patterns=next_allow,
            ask_patterns=next_ask,
            deny_patterns=next_deny,
            approval_handler=next_handler,
        )
        return self._config

    async def evaluate(self, request: ApprovalRequest) -> ApprovalDecision:
        """Evaluate whether ``request`` should be allowed, asked, or denied."""
        tool_name = request.tool_name or request.action
        return evaluate_policy(self._config, tool_name, request.arguments, None)

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Invoke configured interactive approval handler or fail closed with rejection."""
        handler = self._config.approval_handler
        if handler is None:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=False,
                approver_id='system:fail_closed',
                reason='No approval handler configured',
            )
        result = handler(request)
        if inspect.isawaitable(result):
            return await result
        return result


assert isinstance(GuardedApprovalService(ToolGuardConfig()), ApprovalService)
