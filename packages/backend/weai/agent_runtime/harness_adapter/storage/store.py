"""Composite PostgreSQL/SQLAlchemy StorageService backed by AgentRepository."""

from __future__ import annotations

from harness.seams.storage import StorageService
from harness.seams.types import MemoryEntry

from ...repository import AgentRepository
from .memory import MemoryStorageMixin
from .runs import RunsStorageMixin
from .surface import SurfaceStorageMixin
from .tool_ledger import ToolLedgerStorageMixin


class WeAIPostgresStorageStore(
    RunsStorageMixin,
    ToolLedgerStorageMixin,
    SurfaceStorageMixin,
    MemoryStorageMixin,
    StorageService,
):
    """StorageService backed by WeAI's AgentRepository async PostgreSQL/SQLAlchemy tables."""

    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository
        self._memories: dict[tuple[str, str], MemoryEntry] = {}


assert isinstance(WeAIPostgresStorageStore(AgentRepository(None)), StorageService)  # type: ignore[arg-type]
