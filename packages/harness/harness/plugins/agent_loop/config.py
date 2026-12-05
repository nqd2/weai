"""Configuration, constants, errors, and execution state for the agent loop plugin."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from harness.seams.execution import ExecutionPolicy
from harness.seams.types import ChatMessage, RunBinding, RunState, ToolCallBlock, ToolResultBlock

_TERMINAL_OR_PAUSED_STATES: frozenset[RunState] = frozenset(
    {'completed', 'failed', 'cancelled', 'waiting_approval', 'waiting_user_input', 'quarantined'}
)
_RESUMABLE_STATES: frozenset[RunState] = frozenset(
    {'waiting_approval', 'waiting_user_input', 'recovering', 'queued'}
)
_HARD_MAX_PREP_CHARS = 95_000
_HARD_MAX_WIRE_CHARS = 100_000
_HARD_MAX_WIRE_BYTES = 380_000


class AgentLoopError(RuntimeError):
    """Base error raised by AgentLoopRuntime."""


class RunStateConflictError(AgentLoopError):
    """Raised when cancel/resume is requested on an incompatible run state."""


@dataclass(frozen=True, slots=True)
class AgentLoopConfig:
    """Configuration for AgentLoopPlugin."""

    max_steps: int = 40
    lease_ttl_seconds: int = 90
    heartbeat_interval_s: float = 20.0
    default_model: str = 'gpt-4o-mini'
    default_tool_output_budget_chars: int = 24_000
    engine_type: str | None = None
    engine_version: str | None = None


def resolve_config(config: Any) -> AgentLoopConfig:
    """Normalize raw plugin config into an AgentLoopConfig instance."""
    if config is None:
        return AgentLoopConfig()
    if isinstance(config, AgentLoopConfig):
        return config
    if isinstance(config, Mapping):
        return AgentLoopConfig(
            max_steps=int(config.get('max_steps', 40)),
            lease_ttl_seconds=int(config.get('lease_ttl_seconds', 90)),
            heartbeat_interval_s=float(config.get('heartbeat_interval_s', 20.0)),
            default_model=str(config.get('default_model', 'gpt-4o-mini')),
            default_tool_output_budget_chars=int(config.get('default_tool_output_budget_chars', 24_000)),
            engine_type=config.get('engine_type'),
            engine_version=config.get('engine_version'),
        )
    raise TypeError(f'Unsupported AgentLoopPlugin config: {type(config).__name__}')


def resolve_execution_policy(metadata: Mapping[str, Any]) -> ExecutionPolicy | None:
    """Extract an ExecutionPolicy from run metadata if present."""
    raw = metadata.get('policy')
    if isinstance(raw, ExecutionPolicy):
        return raw
    if isinstance(raw, Mapping):
        return ExecutionPolicy(
            mode=raw.get('mode', 'read-only'),
            root=str(raw.get('root', '.')),
            timeout_s=float(raw.get('timeout_s', 30.0)),
            allow_network=bool(raw.get('allow_network', False)),
            allowed_commands=tuple(raw.get('allowed_commands', ())),
        )
    return None


@dataclass
class RunExecutionState:
    """Mutable per-run execution state carried across steps and checkpoints."""

    run_id: str
    session_id: str
    owner_id: str
    binding: RunBinding
    model: str
    messages: list[ChatMessage]
    step: int
    checkpoint_version: int
    metadata: dict[str, Any]
    pending_tool_calls: list[ToolCallBlock]
    completed_step_results: list[ToolResultBlock]
    approvals: dict[str, Any]
    turn_seq_ranges: list[tuple[int, int]]
