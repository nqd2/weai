"""Agent loop lifecycle seam implementing start, stream, cancel, resume, and get_status."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.types import ChatMessage, EventPage, RunBinding, RunStatus, TurnEvent

if TYPE_CHECKING:
    from harness.kernel.context import Context


@dataclass(frozen=True, slots=True)
class ChildLoopOptions:
    """Per-child limits and model selection. An explicit model overrides the parent's default."""

    max_steps: int
    model: str | None
    fallback_model: str


@dataclass(frozen=True, slots=True)
class StartRunRequest:
    """Idempotent request to start or return a bound agent run."""

    run_id: str
    session_id: str
    owner_id: str
    messages: tuple[ChatMessage, ...]
    idempotency_key: str
    binding: RunBinding
    model: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class AgentLoopService(Protocol):
    """Concrete agent loop contract exposed to transports and subagent orchestrators."""

    def create_child_loop(self, ctx: Context, options: ChildLoopOptions) -> AgentLoopService:
        """Create an isolated loop using the child's capabilities and bind its cleanup to the child scope."""
        ...

    async def start(self, request: StartRunRequest) -> RunStatus:
        """Start a run idempotently or return the existing run matching ``idempotency_key``."""
        ...

    def stream(
        self,
        run_id: str,
        *,
        owner_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> AsyncIterator[TurnEvent | EventPage]:
        """Stream durable run events strictly after ``after_sequence`` with gap cues."""
        ...

    async def cancel(
        self,
        run_id: str,
        *,
        owner_id: str,
        reason: str = '',
    ) -> RunStatus:
        """Idempotently request run cancellation without masking quarantined side effects."""
        ...

    async def resume(
        self,
        run_id: str,
        *,
        owner_id: str,
        resolution: Mapping[str, Any] | None = None,
    ) -> RunStatus:
        """Resume a paused run after approval/input or reconciled recovery."""
        ...

    async def get_status(
        self,
        run_id: str,
        *,
        owner_id: str,
    ) -> RunStatus | None:
        """Return owner-scoped status, binding, checkpoint version, and latest sequence."""
        ...


AGENT_LOOP_SERVICE: ServiceKey[AgentLoopService] = ServiceKey('agent_loop')
