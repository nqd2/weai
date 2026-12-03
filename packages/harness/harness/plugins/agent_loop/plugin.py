"""Cordis plugin mounting AgentLoopRuntime onto Context under AGENT_LOOP_SERVICE."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.plugins.agent_loop.config import resolve_config
from harness.plugins.agent_loop.runtime import AgentLoopRuntime
from harness.seams.agent_loop import AGENT_LOOP_SERVICE
from harness.seams.model import MODEL_SERVICE
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class AgentLoopPlugin:
    """Plugin mounting AgentLoopRuntime onto Context under AGENT_LOOP_SERVICE."""

    name: str = 'agent-loop'
    inject: Sequence[ServiceKey[Any]] = (STORAGE_SERVICE, MODEL_SERVICE)
    optional: Sequence[ServiceKey[Any]] = (TOOL_SERVICE, PROMPT_SERVICE, SKILL_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount AgentLoopRuntime, bind scope disposer, and provide AGENT_LOOP_SERVICE."""
        resolved = resolve_config(config)
        runtime = AgentLoopRuntime(ctx, resolved)
        ctx.scope.effect(runtime.dispose)
        ctx.provide(AGENT_LOOP_SERVICE, runtime)
