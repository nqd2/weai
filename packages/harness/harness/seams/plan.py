"""Plan-mode state and write-gating capability seam."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey

ExecutionPhase = Literal['plan', 'execute', 'review']
PlanStepStatus = Literal['pending', 'in_progress', 'completed', 'skipped', 'failed']


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class PlanStep:
    """Single tracked step within an execution plan."""

    step_id: str
    title: str
    description: str = ''
    status: PlanStepStatus = 'pending'


@dataclass(frozen=True, slots=True)
class PlanState:
    """Current planning phase and step checklist for a run."""

    run_id: str
    phase: ExecutionPhase
    steps: tuple[PlanStep, ...] = ()
    approved: bool = False
    updated_at: dt.datetime = field(default_factory=_utc_now)


@runtime_checkable
class PlanService(Protocol):
    """Run-scoped plan mode controller gating mutating tools during planning."""

    async def get_plan(self, run_id: str, *, owner_id: str) -> PlanState | None:
        """Return the current plan state for ``run_id`` if any."""
        ...

    async def set_phase(
        self,
        run_id: str,
        *,
        owner_id: str,
        phase: ExecutionPhase,
    ) -> PlanState:
        """Transition a run between ``plan``, ``execute``, and ``review`` phases."""
        ...

    async def update_steps(
        self,
        run_id: str,
        *,
        owner_id: str,
        steps: Sequence[PlanStep],
    ) -> PlanState:
        """Replace the ordered plan checklist for ``run_id``."""
        ...

    async def is_tool_allowed(
        self,
        run_id: str,
        *,
        tool_name: str,
        read_only: bool,
    ) -> bool:
        """Return whether ``tool_name`` is permitted in the run's current phase."""
        ...


PLAN_SERVICE: ServiceKey[PlanService] = ServiceKey('plan')
