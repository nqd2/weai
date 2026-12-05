from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from harness.seams.tools import ToolDefinition, ToolExecutionContext, ToolHandler, ToolService
from harness.seams.types import ToolResultBlock

_MUTATING_MEMORY_TOOLS: frozenset[str] = frozenset(
    {'remember', 'forget', 'memory_write', 'memory_delete', 'save_memory', 'delete_memory'}
)


def _is_stripped_tool(defn: ToolDefinition | None, name: str, stripped_names: frozenset[str]) -> bool:
    if name in stripped_names:
        return True
    if defn is not None and not defn.read_only and 'memory' in defn.name.lower():
        return True
    return False


class _FilteredToolService:
    """Scoped ToolService wrapper stripping mutating memory tools from child subagents."""

    def __init__(self, inner: ToolService, stripped_names: frozenset[str]) -> None:
        self._inner = inner
        self._stripped = stripped_names

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> Callable[[], None]:
        """Delegate registration to parent ToolService unless tool is stripped."""
        if _is_stripped_tool(definition, definition.name, self._stripped):
            return lambda: None
        return self._inner.register(definition, handler)

    def unregister(self, name: str) -> bool:
        """Delegate unregister to parent ToolService."""
        return self._inner.unregister(name)

    def get(self, name: str) -> ToolDefinition | None:
        """Return tool metadata if visible in this subagent scope."""
        defn = self._inner.get(name)
        if defn is None or _is_stripped_tool(defn, name, self._stripped):
            return None
        return defn

    def list_schemas(self) -> tuple[ToolDefinition, ...]:
        """Return non-stripped tool definitions for the subagent."""
        return tuple(
            defn for defn in self._inner.list_schemas() if not _is_stripped_tool(defn, defn.name, self._stripped)
        )

    async def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock:
        """Deny stripped tools fail-closed; delegate allowed tools."""
        defn = self._inner.get(name)
        if _is_stripped_tool(defn, name, self._stripped):
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=f'Denied: tool {name!r} is stripped from subagent tool set',
                is_error=True,
            )
        return await self._inner.invoke(name, arguments, ctx)
