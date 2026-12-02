"""Tool registry and guarded execution capability seam."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.execution import ExecutionPolicy
from harness.seams.types import Principal, ToolResultBlock


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Declarative metadata and JSON schema for a harness tool."""

    name: str
    description: str
    parameters_schema: Mapping[str, Any] = field(default_factory=dict)
    read_only: bool = False
    idempotent: bool = False
    requires_approval: bool = False


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    """Per-invocation security and execution context passed to tool handlers."""

    run_id: str
    session_id: str
    call_id: str
    principal: Principal
    policy: ExecutionPolicy | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


ToolHandler = Callable[[Mapping[str, Any], ToolExecutionContext], Awaitable[Any]]


@runtime_checkable
class ToolService(Protocol):
    """Scoped tool registry and guarded invocation pipeline."""

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> Callable[[], None]:
        """Register a tool and return a disposer callable."""
        ...

    def unregister(self, name: str) -> bool:
        """Unregister a tool by name."""
        ...

    def get(self, name: str) -> ToolDefinition | None:
        """Return tool metadata by name if registered."""
        ...

    def list_schemas(self) -> tuple[ToolDefinition, ...]:
        """Return all currently visible tool definitions."""
        ...

    async def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock:
        """Execute a tool through guard, ledger, and output-bounding pipelines."""
        ...


TOOL_SERVICE: ServiceKey[ToolService] = ServiceKey('tools')
