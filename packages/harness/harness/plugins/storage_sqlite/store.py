"""Composed SqliteStorageStore implementing StorageService over a shared SQLite connection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, TypeVar

import aiosqlite

from harness.plugins.storage_sqlite.checkpoints import CheckpointsRepository
from harness.plugins.storage_sqlite.connection import SqliteConnectionManager
from harness.plugins.storage_sqlite.events_surface import EventsSurfaceRepository
from harness.plugins.storage_sqlite.leases import LeasesRepository
from harness.plugins.storage_sqlite.memory import MemoryRepository
from harness.plugins.storage_sqlite.sessions_runs import SessionsRunsRepository
from harness.plugins.storage_sqlite.tool_ledger import ToolLedgerRepository
from harness.seams.storage import StorageService, SurfaceView
from harness.seams.types import (
    Checkpoint,
    ConversationEngineBinding,
    EventPage,
    LeaseRecord,
    MemoryEntry,
    RunBinding,
    RunState,
    RunStatus,
    SessionRecord,
    SurfaceOp,
    ToolInvocationRecord,
    TurnEvent,
)

T = TypeVar('T')


class SqliteStorageStore:
    """Async SQLite WAL implementation of the StorageService seam."""

    def __init__(self, db_path: str | Path = '.harness/state.sqlite3', *, busy_timeout_ms: int = 5000) -> None:
        self._conn_mgr = SqliteConnectionManager(db_path, busy_timeout_ms=busy_timeout_ms)
        self._sessions_runs = SessionsRunsRepository(self._conn_mgr)
        self._events_surface = EventsSurfaceRepository(self._conn_mgr)
        self._checkpoints = CheckpointsRepository(self._conn_mgr)
        self._tool_ledger = ToolLedgerRepository(self._conn_mgr)
        self._leases = LeasesRepository(self._conn_mgr)
        self._memory = MemoryRepository(self._conn_mgr)

    async def initialize(self) -> None:
        """Open the SQLite connection, enable WAL mode, and create normalized tables."""
        await self._conn_mgr.initialize()

    async def close(self) -> None:
        """Close the underlying SQLite connection if open."""
        await self._conn_mgr.close()

    async def _ensure_conn(self) -> aiosqlite.Connection:
        return await self._conn_mgr.ensure_conn()

    async def _run_write(self, fn: Callable[[aiosqlite.Connection], Awaitable[T]]) -> T:
        return await self._conn_mgr.run_write(fn)

    async def _fetchone(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> aiosqlite.Row | None:
        return await self._conn_mgr.fetchone(conn, sql, params)

    async def _fetchall(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> list[aiosqlite.Row]:
        return await self._conn_mgr.fetchall(conn, sql, params)

    async def create_or_get_session(
        self,
        session_id: str,
        *,
        owner_id: str,
        binding: ConversationEngineBinding,
        metadata: Mapping[str, Any] | None = None,
    ) -> SessionRecord:
        """Create a session or return the existing one, rejecting owner or binding mismatches."""
        return await self._sessions_runs.create_or_get_session(
            session_id, owner_id=owner_id, binding=binding, metadata=metadata
        )

    async def list_sessions(
        self,
        owner_id: str,
        *,
        limit: int = 100,
    ) -> tuple[SessionRecord, ...]:
        """List persisted sessions owned by ``owner_id`` ordered newest first."""
        return await self._sessions_runs.list_sessions(owner_id, limit=limit)

    async def create_or_get_run(
        self,
        run_id: str,
        *,
        session_id: str,
        owner_id: str,
        binding: RunBinding,
        idempotency_key: str,
        request_hash: str,
    ) -> RunStatus:
        """Idempotently create or return a run keyed by idempotency_key."""
        return await self._sessions_runs.create_or_get_run(
            run_id,
            session_id=session_id,
            owner_id=owner_id,
            binding=binding,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    async def append_event(
        self,
        run_id: str,
        *,
        session_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        event_id: str | None = None,
        surface_op: SurfaceOp | None = None,
    ) -> TurnEvent:
        """Persist an event with a monotonically increasing per-run sequence."""
        return await self._events_surface.append_event(
            run_id,
            session_id=session_id,
            kind=kind,
            payload=payload,
            event_id=event_id,
            surface_op=surface_op,
        )

    async def list_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 200,
        owner_id: str | None = None,
    ) -> EventPage:
        """Replay events strictly after after_sequence and flag any sequence gap."""
        return await self._events_surface.list_events(
            run_id, after_sequence=after_sequence, limit=limit, owner_id=owner_id
        )

    async def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Persist a versioned checkpoint bound to a specific RunBinding."""
        return await self._checkpoints.save_checkpoint(checkpoint)

    async def load_checkpoint(
        self,
        run_id: str,
        *,
        expected_binding: RunBinding | None = None,
    ) -> Checkpoint | None:
        """Load the latest checkpoint for run_id, rejecting mismatched bindings."""
        return await self._checkpoints.load_checkpoint(run_id, expected_binding=expected_binding)

    async def claim_tool_invocation(
        self,
        run_id: str,
        *,
        call_id: str,
        tool_name: str,
        arguments_hash: str,
        idempotency_key: str | None = None,
    ) -> ToolInvocationRecord:
        """Atomically claim or inspect an existing durable tool invocation record."""
        return await self._tool_ledger.claim_tool_invocation(
            run_id,
            call_id=call_id,
            tool_name=tool_name,
            arguments_hash=arguments_hash,
            idempotency_key=idempotency_key,
        )

    async def complete_tool_invocation(
        self,
        invocation_key: str,
        *,
        result: Any = None,
        artifact_id: str | None = None,
    ) -> ToolInvocationRecord:
        """Mark a claimed tool invocation as completed."""
        return await self._tool_ledger.complete_tool_invocation(
            invocation_key, result=result, artifact_id=artifact_id
        )

    async def fail_tool_invocation(
        self,
        invocation_key: str,
        *,
        error: str,
        uncertain: bool = False,
    ) -> ToolInvocationRecord:
        """Mark a tool invocation as failed, or quarantine as outcome_unknown when uncertain."""
        return await self._tool_ledger.fail_tool_invocation(
            invocation_key, error=error, uncertain=uncertain
        )

    async def reconcile_tool_invocation(
        self,
        invocation_key: str,
        *,
        resolution: Literal['completed', 'failed'],
        result: Any = None,
        error: str | None = None,
        reconciled_by: str,
    ) -> ToolInvocationRecord:
        """Explicitly reconcile a quarantined outcome_unknown invocation."""
        return await self._tool_ledger.reconcile_tool_invocation(
            invocation_key,
            resolution=resolution,
            result=result,
            error=error,
            reconciled_by=reconciled_by,
        )

    async def list_quarantined_invocations(
        self,
        run_id: str,
        *,
        owner_id: str | None = None,
    ) -> tuple[ToolInvocationRecord, ...]:
        """List quarantined ``outcome_unknown`` tool invocations for ``run_id``."""
        return await self._tool_ledger.list_quarantined_invocations(run_id, owner_id=owner_id)

    async def project_surface(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> SurfaceView:
        """Apply lossless SurfaceOp replacements over the immutable event log."""
        return await self._events_surface.project_surface(
            run_id, after_sequence=after_sequence, limit=limit
        )

    async def acquire_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Acquire or take over an expired run execution lease with a new fencing token."""
        return await self._leases.acquire_lease(run_id, owner_token=owner_token, ttl_seconds=ttl_seconds)

    async def heartbeat_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        fencing_token: int,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Renew an active lease only if owner_token and fencing_token match."""
        return await self._leases.heartbeat_lease(
            run_id, owner_token=owner_token, fencing_token=fencing_token, ttl_seconds=ttl_seconds
        )

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""
        return await self._memory.save_memory(entry)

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
        return await self._memory.search_memory(
            owner_id, namespace=namespace, query=query, tags=tags, limit=limit
        )

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by owner_id."""
        return await self._memory.delete_memory(memory_id, owner_id=owner_id)

    async def get_run_status(self, run_id: str, *, owner_id: str | None = None) -> RunStatus | None:
        """Return owner-scoped run status, binding, checkpoint version, and latest sequence."""
        return await self._sessions_runs.get_run_status(run_id, owner_id=owner_id)

    async def update_run_status(
        self,
        run_id: str,
        *,
        status: RunState,
        cancel_requested: bool | None = None,
        error: str | None = None,
        fencing_token: int | None = None,
    ) -> RunStatus:
        """Update run status, enforcing fencing token checks and quarantine blocks."""
        return await self._sessions_runs.update_run_status(
            run_id,
            status=status,
            cancel_requested=cancel_requested,
            error=error,
            fencing_token=fencing_token,
        )


assert isinstance(SqliteStorageStore(':memory:'), StorageService)
