from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from harness.kernel.scope import ForkScope
from harness.plugins.mcp_bridge.config import (
    McpAccessError,
    McpBridgeConfig,
    McpServerNotFoundError,
    _check_owner_access,
    _coerce_server,
)
from harness.plugins.mcp_bridge.server_plugin import _McpServerPlugin, _MountedServerState
from harness.seams.mcp import McpServerConfig, McpService, McpToolSpec

if TYPE_CHECKING:
    from harness.kernel.context import Context


class McpBridgeService:
    """Credential-isolated MCP discovery and invocation gateway managing one ForkScope per server."""

    def __init__(self, *, ctx: Context, config: McpBridgeConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._servers: dict[str, _MountedServerState] = {}
        self._forks: dict[str, ForkScope] = {}

    def _register_state(self, server_id: str, state: _MountedServerState) -> None:
        self._servers[server_id] = state

    def _unregister_state(self, server_id: str, state: _MountedServerState) -> None:
        if self._servers.get(server_id) is state:
            self._servers.pop(server_id, None)

    async def _resolve_credentials(
        self,
        cfg: McpServerConfig,
        *,
        owner_id: str | None = None,
    ) -> dict[str, str]:
        merged: dict[str, str] = {}
        if cfg.server_id in self._config.credentials:
            merged.update({str(k): str(v) for k, v in self._config.credentials[cfg.server_id].items()})
        if owner_id:
            scoped_key = f'{owner_id}:{cfg.server_id}'
            if scoped_key in self._config.credentials:
                merged.update({str(k): str(v) for k, v in self._config.credentials[scoped_key].items()})
        if self._config.credential_provider is not None:
            provided = self._config.credential_provider(owner_id or '', cfg.server_id)
            if hasattr(provided, '__await__'):
                provided = await provided
            if isinstance(provided, Mapping):
                merged.update({str(k): str(v) for k, v in provided.items()})
        return merged

    async def mount_server(self, server_config: McpServerConfig | Mapping[str, Any]) -> ForkScope:
        """Mount one MCP server into its own isolated ForkScope."""
        cfg = _coerce_server(server_config)
        if cfg.server_id in self._forks:
            await self.unmount_server(cfg.server_id)
        fork_scope = await self._ctx.plugin(
            _McpServerPlugin(self, cfg.server_id),
            cfg,
            entry_id=f'mcp:{cfg.server_id}',
        )
        self._forks[cfg.server_id] = fork_scope
        fork_scope.effect(lambda sid=cfg.server_id, fs=fork_scope: self._drop_fork(sid, fs))
        return fork_scope

    def _drop_fork(self, server_id: str, fork_scope: ForkScope) -> None:
        if self._forks.get(server_id) is fork_scope:
            self._forks.pop(server_id, None)

    async def unmount_server(self, server_id: str) -> bool:
        """Unmount a server ForkScope, removing registered tools and closing its client session."""
        fork_scope = self._forks.pop(server_id, None)
        if fork_scope is None:
            return False
        await fork_scope.dispose()
        return True

    async def reload_server(
        self,
        server_id: str,
        new_config: McpServerConfig | Mapping[str, Any] | None = None,
    ) -> ForkScope:
        """Reload a server ForkScope in-place with automatic rollback if reconnect fails."""
        fork_scope = self._forks.get(server_id)
        if fork_scope is None:
            if new_config is None:
                raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
            return await self.mount_server(new_config)
        target_cfg = _coerce_server(new_config) if new_config is not None else fork_scope.config
        await fork_scope.update(target_cfg)
        return fork_scope

    async def list_servers(self, *, owner_id: str) -> tuple[McpServerConfig, ...]:
        """List configured MCP servers accessible to ``owner_id``."""
        return tuple(
            self._servers[sid].config
            for sid in sorted(self._servers)
            if _check_owner_access(self._servers[sid].config, owner_id)
        )

    async def list_tools(
        self,
        server_id: str | None = None,
        *,
        owner_id: str,
    ) -> tuple[McpToolSpec, ...]:
        """Discover tools from one or all accessible MCP servers."""
        if server_id is not None:
            state = self._servers.get(server_id)
            if state is None:
                raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
            if not _check_owner_access(state.config, owner_id):
                raise McpAccessError(f'Owner {owner_id!r} cannot access MCP server {server_id!r}')
            return state.specs

        all_specs: list[McpToolSpec] = []
        for sid in sorted(self._servers):
            state = self._servers[sid]
            if _check_owner_access(state.config, owner_id):
                all_specs.extend(state.specs)
        return tuple(all_specs)

    async def invoke(
        self,
        server_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        owner_id: str,
        run_id: str,
    ) -> Any:
        """Invoke an MCP tool with per-owner isolation, rate limiting, timeout, and audit events."""
        state = self._servers.get(server_id)
        if state is None:
            raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
        if not _check_owner_access(state.config, owner_id):
            raise McpAccessError(f'Owner {owner_id!r} cannot invoke tools on MCP server {server_id!r}')

        state.limiter.acquire(server_id)
        await self._ctx.events.serial(
            'mcp/invoke',
            {'server_id': server_id, 'tool_name': tool_name, 'owner_id': owner_id, 'run_id': run_id},
        )
        return await asyncio.wait_for(
            state.session.call_tool(tool_name, dict(arguments)),
            timeout=state.timeout_s,
        )


assert isinstance(McpBridgeService(ctx=None, config=McpBridgeConfig()), McpService)  # type: ignore[arg-type]
