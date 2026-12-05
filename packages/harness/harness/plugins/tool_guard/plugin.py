"""Cordis plugin mounting GuardedApprovalService, GuardedToolService, and tool/guard hook."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.tool_guard.config import resolve_config
from harness.plugins.tool_guard.policy import GuardedApprovalService
from harness.plugins.tool_guard.service import GuardedToolService
from harness.seams.approval import APPROVAL_SERVICE
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class ToolGuardLedgerPlugin:
    """Plugin providing TOOL_SERVICE and APPROVAL_SERVICE with durable ledger and guard hooks."""

    name: str = 'tool-guard-ledger'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (STORAGE_SERVICE, ARTIFACT_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount GuardedApprovalService, GuardedToolService, and tool/guard hook onto ``ctx``."""
        resolved = resolve_config(config)
        storage = ctx.try_get(STORAGE_SERVICE)
        artifacts = ctx.try_get(ARTIFACT_SERVICE)
        approval_service = GuardedApprovalService(resolved)
        tool_service = GuardedToolService(
            kernel_ctx=ctx,
            config=resolved,
            approval_service=approval_service,
            storage=storage,
            artifacts=artifacts,
        )
        if resolved.provide_approval_service:
            ctx.provide(APPROVAL_SERVICE, approval_service)
        ctx.provide(TOOL_SERVICE, tool_service)
        ctx.events.on('tool/guard', tool_service.on_tool_guard, priority=100)
