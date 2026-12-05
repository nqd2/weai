"""Cordis plugin mounting SqliteStorageStore onto Context under STORAGE_SERVICE."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.plugins.storage_sqlite.errors import resolve_config
from harness.plugins.storage_sqlite.store import SqliteStorageStore
from harness.seams.storage import STORAGE_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class SqliteStoragePlugin:
    """Plugin mounting SqliteStorageStore onto a Context under STORAGE_SERVICE."""

    name: str = 'storage-sqlite'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Initialize SQLite WAL storage, provide STORAGE_SERVICE, and close on scope dispose."""
        resolved = resolve_config(config)
        store = SqliteStorageStore(resolved.db_path, busy_timeout_ms=resolved.busy_timeout_ms)
        await store.initialize()
        ctx.scope.effect(store.close)
        ctx.provide(STORAGE_SERVICE, store)
