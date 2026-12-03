"""Owner-scoped memory storage operations."""

from __future__ import annotations

from collections.abc import Sequence

from harness.seams.types import MemoryEntry


class MemoryStorageMixin:
    """Owner-scoped memory CRUD methods for WeAIPostgresStorageStore."""

    _memories: dict[tuple[str, str], MemoryEntry]

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""
        self._memories[(entry.owner_id, entry.memory_id)] = entry
        return entry

    async def search_memory(
        self,
        owner_id: str,
        *,
        namespace: str | None = None,
        query: str | None = None,
        tags: Sequence[str] = (),
        limit: int = 20,
    ) -> tuple[MemoryEntry, ...]:
        """Search owner-scoped memory entries."""
        matches: list[MemoryEntry] = []
        q = query.lower().strip() if query else ''
        req_tags = set(tags)
        for (item_owner, _), entry in self._memories.items():
            if item_owner != owner_id:
                continue
            if namespace is not None and entry.namespace != namespace:
                continue
            if req_tags and not req_tags.issubset(set(entry.tags)):
                continue
            if q and q not in entry.key.lower() and q not in entry.content.lower():
                continue
            matches.append(entry)
            if len(matches) >= limit:
                break
        return tuple(matches)

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by owner_id."""
        return self._memories.pop((owner_id, memory_id), None) is not None
