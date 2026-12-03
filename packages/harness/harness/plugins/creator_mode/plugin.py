"""Cordis plugin mounting CreatorModeService and Tier 2 tool/guard & tool/execute hooks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.creator_mode.schemas import resolve_config
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE, CreatorModeService
from harness.plugins.creator_mode.tools import build_creator_tool_specs
from harness.seams.approval import ApprovalDecision
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context


class CreatorModePlugin:
    """Plugin providing Tier 1 safe introspection/declarative hot-reload and Tier 2 gated local code plugins."""

    name: str = 'creator-mode'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount CreatorModeService, register Creator Mode tools, and enforce Tier 2 guard policy."""
        resolved = resolve_config(config)
        service = CreatorModeService(ctx=ctx, config=resolved)
        ctx.provide(CREATOR_MODE_SERVICE, service)
        ctx.events.on('tool/guard', lambda payload: self._guard_code_plugin_tools(service, payload), priority=-200)
        ctx.events.on(
            'tool/execute',
            lambda payload, nxt: self._record_guard_pass(service, payload, nxt),
            priority=-200,
        )
        ctx.inject([TOOL_SERVICE], lambda inj_ctx: self._register_tools(inj_ctx, service))

    async def _record_guard_pass(
        self,
        service: CreatorModeService,
        payload: Any,
        nxt: Any,
    ) -> Any:
        if isinstance(payload, Mapping) and payload.get('name') == 'load_python_plugin':
            tool_ctx = payload.get('ctx')
            if isinstance(tool_ctx, ToolExecutionContext) and service.allow_code_plugins():
                service._mark_guard_approved(tool_ctx.run_id, tool_ctx.call_id)
        return await nxt(payload)

    def _guard_code_plugin_tools(self, service: CreatorModeService, payload: Any) -> ApprovalDecision | None:
        if not isinstance(payload, Mapping):
            return None
        tool_name = str(payload.get('tool_name', ''))
        if tool_name not in ('propose_python_plugin', 'load_python_plugin'):
            return None
        if not service.allow_code_plugins():
            return ApprovalDecision(
                decision='deny',
                reason=f'Tool {tool_name!r} is hard-blocked because allow_code_plugins=False',
            )
        return ApprovalDecision(
            decision='ask',
            reason=f'Tier 2 code plugin tool {tool_name!r} requires explicit approval',
        )

    def _register_tools(self, inj_ctx: Context, service: CreatorModeService) -> None:
        tool_service = inj_ctx.get(TOOL_SERVICE)
        for definition, handler in build_creator_tool_specs(service):
            disposer = tool_service.register(definition, handler)
            inj_ctx.scope.effect(disposer)
