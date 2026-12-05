"""Transactional persistence and recovery for agent sessions and turns."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import utcnow
from .repo import (
    ArtifactRepoMixin,
    EventRepoMixin,
    LeaseRepoMixin,
    SessionRepoMixin,
    StaleRunError,
    ToolLedgerRepoMixin,
    TurnRepoMixin,
    _require_current_run,
    _same_json_value,
    _utc_datetime,
)

__all__ = [
    'AgentRepository',
    'StaleRunError',
    '_require_current_run',
    '_same_json_value',
    '_utc_datetime',
    'utcnow',
]


class AgentRepository(
    SessionRepoMixin,
    TurnRepoMixin,
    EventRepoMixin,
    LeaseRepoMixin,
    ToolLedgerRepoMixin,
    ArtifactRepoMixin,
):
    """Store durable agent state. Every public mutation commits before returning."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory
