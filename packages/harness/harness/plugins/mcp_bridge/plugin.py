from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.mcp_bridge.config import _resolve_config
from harness.plugins.mcp_bridge.service import McpBridgeService
from harness.seams.mcp import MCP_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class McpBridgePlugin:
    """Plugin providing MCP_SERVICE and mounting each configured MCP server in its own ForkScope."""

    name: str = 'mcp-bridge'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount McpBridgeService and spawn one child ForkScope per configured server."""
        resolved = _resolve_config(config)
        service = McpBridgeService(ctx=ctx, config=resolved)
        ctx.provide(MCP_SERVICE, service)
        for server_cfg in resolved.servers:
            await service.mount_server(server_cfg)
