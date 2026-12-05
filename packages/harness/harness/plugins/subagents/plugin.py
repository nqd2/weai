from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.runtime import create_scoped_child_loop
from harness.plugins.subagents.config import SubagentsConfig, _resolve_config
from harness.plugins.subagents.service import DefaultSubagentService
from harness.plugins.subagents.tools import _build_subagent_tool_specs
from harness.seams.subagents import SUBAGENT_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolService

if TYPE_CHECKING:
    from harness.kernel.context import Context


class SubagentsPlugin:
    """Plugin providing SUBAGENT_SERVICE, isolated child spawning, cascading cancel, and tools."""

    name: str = 'subagents'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = SubagentsConfig

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DefaultSubagentService, abort/wakeup listeners, and subagent tools."""
        resolved = _resolve_config(config)
        service = DefaultSubagentService(ctx, resolved, create_scoped_child_loop)
        ctx.scope.effect(service.dispose)
        ctx.provide(SUBAGENT_SERVICE, service)

        ctx.events.on('agent/turn-aborting', service.on_turn_aborting)
        ctx.events.on('agent/turn-stopping', service.on_turn_stopping)

        def _mount_tools(tool_ctx: Context) -> None:
            tools: ToolService = tool_ctx.get(TOOL_SERVICE)
            for definition, handler in _build_subagent_tool_specs(service, resolved):
                tool_ctx.scope.effect(tools.register(definition, handler))

        ctx.inject((TOOL_SERVICE,), _mount_tools, name='subagents-tools')
