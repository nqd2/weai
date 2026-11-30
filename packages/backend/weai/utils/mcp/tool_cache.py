"""TTL cache for discovered MCP tool specifications, definitions, and instructions.

Authorization and OAuth grants are never cached here; callers must always verify
current user access and auth before returning a cached tool listing.
"""

from __future__ import annotations

import copy
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Iterable

DEFAULT_MCP_TOOL_CACHE_TTL_SECONDS = 300.0
MAX_MCP_TOOL_CACHE_ENTRIES = 256


@dataclass(frozen=True)
class CachedMCPTools:
    tool_specs: list[dict]
    tool_definitions: dict[str, dict]
    instructions: str | None
    expires_at: float


def _normalize_filter_list(filter_list: Iterable[str] | str | None) -> tuple[str, ...]:
    if not filter_list:
        return ()
    if isinstance(filter_list, str):
        items = filter_list.split(',')
    else:
        items = filter_list
    return tuple(item.strip() for item in items if isinstance(item, str) and item.strip())


class MCPToolSpecCache:
    """Bounded in-memory TTL cache keyed by (server_id, url, filter_list, user_id)."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_MCP_TOOL_CACHE_TTL_SECONDS,
        max_entries: int = MAX_MCP_TOOL_CACHE_ENTRIES,
        clock=time.monotonic,
    ):
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._clock = clock
        self._entries: OrderedDict[tuple[str, str, tuple[str, ...], str], CachedMCPTools] = OrderedDict()

    @staticmethod
    def _make_key(
        server_id: str,
        url: str,
        filter_list: Iterable[str] | str | None,
        user_id: str | None,
    ) -> tuple[str, str, tuple[str, ...], str]:
        return (
            str(server_id or ''),
            str(url or ''),
            _normalize_filter_list(filter_list),
            str(user_id or ''),
        )

    def _evict_expired(self, now: float) -> None:
        expired_keys = [key for key, entry in self._entries.items() if entry.expires_at <= now]
        for key in expired_keys:
            self._entries.pop(key, None)

    def get(
        self,
        server_id: str,
        url: str,
        filter_list: Iterable[str] | str | None,
        user_id: str | None,
    ) -> CachedMCPTools | None:
        key = self._make_key(server_id, url, filter_list, user_id)
        entry = self._entries.get(key)
        if entry is None:
            return None
        now = self._clock()
        if entry.expires_at <= now:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return CachedMCPTools(
            tool_specs=copy.deepcopy(entry.tool_specs),
            tool_definitions=copy.deepcopy(entry.tool_definitions),
            instructions=entry.instructions,
            expires_at=entry.expires_at,
        )

    def set(
        self,
        server_id: str,
        url: str,
        filter_list: Iterable[str] | str | None,
        user_id: str | None,
        *,
        tool_specs: list[dict],
        tool_definitions: dict[str, dict],
        instructions: str | None,
        ttl_seconds: float | None = None,
    ) -> None:
        ttl = self.ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        if ttl <= 0:
            return
        now = self._clock()
        self._evict_expired(now)
        key = self._make_key(server_id, url, filter_list, user_id)
        self._entries[key] = CachedMCPTools(
            tool_specs=copy.deepcopy(tool_specs),
            tool_definitions=copy.deepcopy(tool_definitions),
            instructions=instructions,
            expires_at=now + ttl,
        )
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def invalidate(self, *, server_id: str | None = None, user_id: str | None = None) -> int:
        if server_id is None and user_id is None:
            removed = len(self._entries)
            self._entries.clear()
            return removed
        target_keys = [
            key
            for key in self._entries
            if (server_id is None or key[0] == str(server_id))
            and (user_id is None or key[3] == str(user_id))
        ]
        for key in target_keys:
            self._entries.pop(key, None)
        return len(target_keys)

    def clear(self) -> int:
        return self.invalidate()


mcp_tool_cache = MCPToolSpecCache()


def invalidate_mcp_tool_cache(*, server_id: str | None = None, user_id: str | None = None) -> int:
    return mcp_tool_cache.invalidate(server_id=server_id, user_id=user_id)
