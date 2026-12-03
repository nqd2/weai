"""Storage capability seam for sessions, runs, durable events, checkpoints, leases, and memory."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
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


@dataclass(frozen=True, slots=True)
class SurfaceView:
    """Projected event stream after applying lossless ``SurfaceOp`` replacements."""

    run_id: str
    events: tuple[TurnEvent, ...] = ()
    replaced_ranges: tuple[SurfaceOp, ...] = ()


@runtime_checkable
class StorageService(Protocol):
    """Durable state, event log, tool ledger, lease, and memory persistence contract."""

    async def create_or_get_session(
        self,
        session_id: str,
        *,
        owner_id: str,
        binding: ConversationEngineBinding,
        metadata: Mapping[str, Any] | None = None,
    ) -> SessionRecord:
        """Create a session or return the existing one, rejecting binding mismatches."""
        ...

    async def list_sessions(
        self,
        owner_id: str,
        *,
        limit: int = 100,
    ) -> tuple[SessionRecord, ...]:
        """List persisted sessions owned by ``owner_id`` ordered newest first."""
        ...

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
        """Idempotently create or return a run keyed by ``idempotency_key``."""
        ...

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
        ...

    async def list_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 200,
        owner_id: str | None = None,
    ) -> EventPage:
        """Replay events strictly after ``after_sequence`` and flag any sequence gap."""
        ...

    async def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Persist a versioned checkpoint bound to a specific ``RunBinding``."""
        ...

    async def load_checkpoint(
        self,
        run_id: str,
        *,
        expected_binding: RunBinding | None = None,
    ) -> Checkpoint | None:
        """Load the latest checkpoint for ``run_id``, rejecting mismatched bindings."""
        ...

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
        ...

    async def complete_tool_invocation(
        self,
        invocation_key: str,
        *,
        result: Any = None,
        artifact_id: str | None = None,
    ) -> ToolInvocationRecord:
        """Mark a claimed tool invocation as completed."""
        ...

    async def fail_tool_invocation(
        self,
        invocation_key: str,
        *,
        error: str,
        uncertain: bool = False,
    ) -> ToolInvocationRecord:
        """Mark a tool invocation as failed, or quarantine as ``outcome_unknown`` when uncertain."""
        ...

    async def reconcile_tool_invocation(
        self,
        invocation_key: str,
        *,
        resolution: Literal['completed', 'failed'],
        result: Any = None,
        error: str | None = None,
        reconciled_by: str,
    ) -> ToolInvocationRecord:
        """Explicitly reconcile a quarantined ``outcome_unknown`` invocation."""
        ...

    async def list_quarantined_invocations(
        self,
        run_id: str,
        *,
        owner_id: str | None = None,
    ) -> tuple[ToolInvocationRecord, ...]:
        """List quarantined ``outcome_unknown`` tool invocations for ``run_id``."""
        ...

    async def project_surface(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> SurfaceView:
        """Apply lossless ``SurfaceOp`` replacements over the immutable event log."""
        ...

    async def acquire_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Acquire or take over an expired run execution lease with a new fencing token."""
        ...

    async def heartbeat_lease(
        self,
        run_id: str,
        *,
        owner_token: str,
        fencing_token: int,
        ttl_seconds: int = 90,
    ) -> LeaseRecord:
        """Renew an active lease only if ``owner_token`` and ``fencing_token`` match."""
        ...

    async def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Create or update an owner-scoped memory entry."""
        ...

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
        ...

    async def delete_memory(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by ``owner_id``."""
        ...

    async def get_run_status(self, run_id: str, *, owner_id: str | None = None) -> RunStatus | None:
        """Return owner-scoped run status, binding, checkpoint version, and latest sequence."""
        ...

    async def update_run_status(
        self,
        run_id: str,
        *,
        status: RunState,
        cancel_requested: bool | None = None,
        error: str | None = None,
        fencing_token: int | None = None,
    ) -> RunStatus:
        """Update run status, enforcing fencing token checks when supplied."""
        ...


STORAGE_SERVICE: ServiceKey[StorageService] = ServiceKey('storage')
