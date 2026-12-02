"""Subagent orchestration capability seam with depth and budget isolation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.types import RunState


@dataclass(frozen=True, slots=True)
class SubagentSpec:
    """Configuration for spawning a child subagent run."""

    task: str
    context: str = ''
    model: str | None = None
    max_depth: int = 3
    timeout_s: float = 300.0
    background: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SubagentHandle:
    """Reference to an active or queued child subagent run."""

    subagent_run_id: str
    parent_run_id: str
    session_id: str
    depth: int
    status: RunState


@dataclass(frozen=True, slots=True)
class SubagentResult:
    """Terminal result returned by a child subagent run."""

    subagent_run_id: str
    status: RunState
    output_text: str = ''
    error: str | None = None


@runtime_checkable
class SubagentService(Protocol):
    """Structured parent-child subagent spawning, awaiting, and cancellation."""

    async def spawn(
        self,
        spec: SubagentSpec,
        *,
        parent_run_id: str,
        parent_session_id: str,
        owner_id: str,
        current_depth: int = 0,
    ) -> SubagentHandle:
        """Spawn a child subagent in an isolated child scope with enforced depth limits."""
        ...

    async def await_result(
        self,
        subagent_run_id: str,
        *,
        owner_id: str,
    ) -> SubagentResult:
        """Wait for a child subagent to reach a terminal state and return its output."""
        ...

    async def cancel(
        self,
        subagent_run_id: str,
        *,
        owner_id: str,
    ) -> bool:
        """Cancel a running child subagent."""
        ...


SUBAGENT_SERVICE: ServiceKey[SubagentService] = ServiceKey('subagents')
