from __future__ import annotations

from typing import TYPE_CHECKING, Any

from harness.plugins.core_tools.config import _resolve_config
from harness.plugins.core_tools.handlers import _CoreToolHandlers
from harness.plugins.core_tools.schemas import _tool_specs
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE
from harness.seams.tools import TOOL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class CoreToolsPlugin:
    """Consumer plugin registering built-in tools strictly through harness service seams."""

    name: str = 'core-tools'
    inject = (FILESYSTEM_SERVICE, SHELL_SERVICE, ARTIFACT_SERVICE, TOOL_SERVICE)
    optional = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register all core tools onto TOOL_SERVICE and clean up on disposal."""
        resolved = _resolve_config(config)
        fs = ctx.get(FILESYSTEM_SERVICE)
        shell = ctx.get(SHELL_SERVICE)
        artifacts = ctx.get(ARTIFACT_SERVICE)
        tools = ctx.get(TOOL_SERVICE)

        handlers = _CoreToolHandlers(fs=fs, shell=shell, artifacts=artifacts, config=resolved)
        ctx.scope.effect(handlers.close)
        for definition, handler in _tool_specs(handlers):
            disposer = tools.register(definition, handler)
            ctx.scope.effect(disposer)
