"""Greenfield V2 AgentRuntime Repository targeting ar_* tables (Feature 30 & 32).

Replatforms AgentRuntime persistence onto:
- ar_conversation_engine_bindings
- ar_run_bindings
- ar_runs
- ar_run_events
- ar_tool_invocations
- ar_checkpoints
- ar_agent_artifacts
- ar_execution_leases
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .repo import (
    V2_ENGINE_TYPE,
    V2_ENGINE_VERSION,
    FencingTokenMismatchError,
    V2BindingRepoMixin,
    V2CheckpointRepoMixin,
    V2EventRepoMixin,
    V2LeaseRepoMixin,
    V2RunRepoMixin,
    V2ToolLedgerRepoMixin,
    _ensure_aware,
    _same_json_value,
    canonical_parameters_hash,
    to_uuid,
)

__all__ = [
    "FencingTokenMismatchError",
    "V2AgentRepository",
    "V2_ENGINE_TYPE",
    "V2_ENGINE_VERSION",
    "_ensure_aware",
    "_same_json_value",
    "canonical_parameters_hash",
    "to_uuid",
]


class V2AgentRepository(
    V2BindingRepoMixin,
    V2LeaseRepoMixin,
    V2EventRepoMixin,
    V2CheckpointRepoMixin,
    V2ToolLedgerRepoMixin,
    V2RunRepoMixin,
):
    """Durable repository for AgentRuntime V2 over ar_* tables."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory
