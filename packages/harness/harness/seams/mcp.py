"""MCP gateway capability seam for tool discovery and isolated invocation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey

McpTransport = Literal['stdio', 'streamable_http', 'sse']


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    """Connection descriptor for an MCP server instance."""

    server_id: str
    name: str
    transport: McpTransport
    endpoint_or_command: str
    args: tuple[str, ...] = ()
    requires_confirmation: bool = True
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class McpToolSpec:
    """Discovered MCP tool definition exposed under a namespaced identifier."""

    server_id: str
    tool_name: str
    namespaced_name: str
    description: str
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    requires_confirmation: bool = True


@runtime_checkable
class McpService(Protocol):
    """Credential-isolated MCP discovery and audited invocation gateway."""

    async def list_servers(self, *, owner_id: str) -> tuple[McpServerConfig, ...]:
        """List configured MCP servers accessible to ``owner_id``."""
        ...

    async def list_tools(
        self,
        server_id: str | None = None,
        *,
        owner_id: str,
    ) -> tuple[McpToolSpec, ...]:
        """Discover tools from one or all accessible MCP servers."""
        ...

    async def invoke(
        self,
        server_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        owner_id: str,
        run_id: str,
    ) -> Any:
        """Invoke an MCP tool with per-owner isolation, timeouts, and audit logging."""
        ...


MCP_SERVICE: ServiceKey[McpService] = ServiceKey('mcp')
