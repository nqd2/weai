"""Agent approval capability seam (strictly separate from document Revision Service approval)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey

ApprovalPolicyDecision = Literal['allow', 'ask', 'deny']


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """Pending agent action or tool execution requiring policy evaluation."""

    request_id: str
    run_id: str
    session_id: str
    owner_id: str
    action: str
    resource_id: str | None = None
    tool_name: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ''
    expires_at: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """Policy evaluation outcome for an action before execution."""

    decision: ApprovalPolicyDecision
    reason: str = ''
    approver_id: str | None = None
    proposal_id: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalResolution:
    """Explicit human/principal decision resolving a paused agent approval request."""

    request_id: str
    approved: bool
    approver_id: str
    reason: str = ''
    resolved_at: dt.datetime | None = None


@runtime_checkable
class ApprovalService(Protocol):
    """Fail-closed policy evaluator and interactive approval bridge for agent actions."""

    async def evaluate(self, request: ApprovalRequest) -> ApprovalDecision:
        """Evaluate whether ``request`` should be allowed, asked, or denied."""
        ...

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Suspend or dispatch an interactive approval request and return its resolution."""
        ...


APPROVAL_SERVICE: ServiceKey[ApprovalService] = ServiceKey('approval')
