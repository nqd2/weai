"""Scoped persistent memory capability seam."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.types import MemoryEntry


@dataclass(frozen=True, slots=True)
class MemoryQuery:
    """Owner-scoped memory search query."""

    owner_id: str
    namespace: str | None = None
    query: str | None = None
    tags: tuple[str, ...] = ()
    limit: int = 20


@runtime_checkable
class MemoryService(Protocol):
    """High-level owner-isolated memory read/write/forget operations."""

    async def remember(
        self,
        owner_id: str,
        *,
        namespace: str,
        key: str,
        content: str,
        tags: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> MemoryEntry:
        """Persist or update a memory entry for ``owner_id``."""
        ...

    async def recall(self, query: MemoryQuery) -> tuple[MemoryEntry, ...]:
        """Recall matching memory entries strictly within ``query.owner_id``."""
        ...

    async def forget(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by ``owner_id``."""
        ...


MEMORY_SERVICE: ServiceKey[MemoryService] = ServiceKey('memory')
