"""Harness plugin mounting WeAIPostgresStorageStore and WeAIArtifactStoreAdapter."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.storage import STORAGE_SERVICE

from ...artifacts import AgentArtifactStore
from ...repository import AgentRepository
from .artifacts import WeAIArtifactStoreAdapter
from .store import WeAIPostgresStorageStore

if TYPE_CHECKING:
    from harness.kernel.context import Context


@dataclass(frozen=True, slots=True)
class PostgresStorageConfig:
    """Configuration for WeAIPostgresStoragePlugin."""

    repository: AgentRepository | None = None
    artifact_store: AgentArtifactStore | None = None


def _resolve_config(config: Any) -> PostgresStorageConfig:
    if config is None:
        return PostgresStorageConfig()
    if isinstance(config, PostgresStorageConfig):
        return config
    if isinstance(config, Mapping):
        return PostgresStorageConfig(
            repository=config.get('repository'),
            artifact_store=config.get('artifact_store'),
        )
    raise TypeError(f'Unsupported WeAIPostgresStoragePlugin config: {type(config).__name__}')


class WeAIPostgresStoragePlugin:
    """Plugin providing STORAGE_SERVICE (and optional ARTIFACT_SERVICE) backed by AgentRepository."""

    name: str = 'weai-postgres-storage'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(
        self,
        repository: AgentRepository | None = None,
        *,
        artifact_store: AgentArtifactStore | None = None,
    ) -> None:
        self._repository = repository
        self._artifact_store = artifact_store

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAIPostgresStorageStore under STORAGE_SERVICE on ``ctx``."""
        resolved = _resolve_config(config)
        repo = resolved.repository or self._repository
        if repo is None:
            from weai.internal.db import AsyncSessionLocal

            repo = AgentRepository(AsyncSessionLocal)
        store = WeAIPostgresStorageStore(repo)
        ctx.provide(STORAGE_SERVICE, store)
        art_store = resolved.artifact_store or self._artifact_store
        if art_store is not None:
            ctx.provide(ARTIFACT_SERVICE, WeAIArtifactStoreAdapter(art_store))
