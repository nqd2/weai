"""Pydantic request DTOs and mutable server runtime state for harness.server."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.bootstrap import HarnessApp
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import SessionRecord


class CreateSessionRequest(BaseModel):
    """Request body for POST /v1/sessions."""

    model_config = ConfigDict(extra='forbid')

    session_id: str | None = None
    engine_type: str = 'harness.loop'
    engine_version: str = 'v1'
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreateRunRequest(BaseModel):
    """Request body for POST /v1/sessions/{session_id}/runs."""

    model_config = ConfigDict(extra='forbid')

    run_id: str | None = None
    messages: list[dict[str, Any]] = Field(default_factory=list)
    prompt: str | None = None
    model: str | None = None
    engine_type: str = 'harness.loop'
    engine_version: str = 'v1'
    engine_run_id: str | None = None
    engine_thread_id: str | None = None
    tool_contract_version: str = 'auto'
    skill_snapshot_version: str = 'auto'
    metadata: dict[str, Any] = Field(default_factory=dict)


class CancelRunRequest(BaseModel):
    """Optional request body for POST /v1/runs/{run_id}/cancel."""

    model_config = ConfigDict(extra='forbid')

    reason: str = ''


class ReconcileInvocationPayload(BaseModel):
    """Payload to reconcile a single quarantined tool invocation."""

    model_config = ConfigDict(extra='forbid')

    invocation_key: str | None = None
    call_id: str | None = None
    resolution: Literal['completed', 'failed']
    result: Any = None
    error: str | None = None
    reconciled_by: str | None = None


class ResumeRunRequest(BaseModel):
    """Request body for POST /v1/runs/{run_id}/resume."""

    model_config = ConfigDict(extra='allow')

    approved: bool | None = None
    call_id: str | None = None
    request_id: str | None = None
    approver_id: str | None = None
    reason: str = ''
    approvals: dict[str, Any] | None = None
    answer: str | None = None
    input: str | None = None
    text: str | None = None
    reconcile: ReconcileInvocationPayload | list[ReconcileInvocationPayload] | None = None
    invocation_key: str | None = None
    reconciliation_resolution: Literal['completed', 'failed'] | None = None
    result: Any = None
    error: str | None = None
    resume_after_reconcile: bool = True
    resolution: dict[str, Any] | None = None


class ReloadPluginsRequest(BaseModel):
    """Optional request body for POST /v1/plugins/reload."""

    model_config = ConfigDict(extra='forbid')

    patch: dict[str, Any] | None = None


@dataclass
class ServerState:
    """Mutable server runtime state bound onto FastAPI app.state."""

    harness_app: HarnessApp
    default_owner_id: str
    default_model: str | None
    sessions: dict[str, SessionRecord] = field(default_factory=dict)


async def ensure_started(state: ServerState) -> None:
    """Lazily start the underlying HarnessApp when requests skip ASGI lifespan."""
    if not state.harness_app._started:
        await state.harness_app.start()


def get_storage(state: ServerState) -> StorageService:
    """Return the mounted StorageService from ServerState."""
    return state.harness_app.ctx.get(STORAGE_SERVICE)


def get_agent_loop(state: ServerState) -> AgentLoopService:
    """Return the mounted AgentLoopService from ServerState."""
    return state.harness_app.ctx.get(AGENT_LOOP_SERVICE)
