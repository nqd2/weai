"""Canonical immutable value types shared across harness capability seams."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

RunState = Literal[
    'queued',
    'running',
    'waiting_approval',
    'waiting_user_input',
    'recovering',
    'completed',
    'failed',
    'cancelled',
    'quarantined',
]

ToolInvocationStatus = Literal[
    'claimed',
    'completed',
    'failed',
    'outcome_unknown',
    'reconciled',
]

MessageRole = Literal['system', 'developer', 'user', 'assistant', 'tool']


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """Immutable reference to a content-addressed artifact."""

    artifact_id: str
    sha256: str
    size_bytes: int
    owner_id: str
    content_type: str = 'text/plain; charset=utf-8'
    created_at: dt.datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class TextBlock:
    """Canonical plain-text content block."""

    text: str
    type: Literal['text'] = 'text'


@dataclass(frozen=True, slots=True)
class ThinkingBlock:
    """Canonical model reasoning/thinking content block."""

    thinking: str
    signature: str | None = None
    type: Literal['thinking'] = 'thinking'


@dataclass(frozen=True, slots=True)
class ToolCallBlock:
    """Canonical tool invocation request block."""

    call_id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    type: Literal['tool_call'] = 'tool_call'


@dataclass(frozen=True, slots=True)
class ToolResultBlock:
    """Canonical tool invocation result block."""

    call_id: str
    name: str
    content: str | Sequence[ContentBlock] = ''
    is_error: bool = False
    artifact_ref: ArtifactRef | None = None
    type: Literal['tool_result'] = 'tool_result'


ContentBlock = TextBlock | ThinkingBlock | ToolCallBlock | ToolResultBlock


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """Normalized conversation message passed across prompt and model seams."""

    role: MessageRole
    content: str | tuple[ContentBlock, ...]
    name: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller identity propagated through execution scopes."""

    user_id: str
    roles: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    tenant_id: str | None = None
    scopes: tuple[str, ...] = ()
    is_internal: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ConversationEngineBinding:
    """Immutable engine binding pinned to a conversation."""

    engine_type: str
    engine_version: str


@dataclass(frozen=True, slots=True)
class RunBinding:
    """Execution binding pinned to an individual run."""

    engine_type: str
    engine_version: str
    engine_run_id: str
    engine_thread_id: str
    tool_contract_version: str
    skill_snapshot_version: str

    def matches_conversation(self, conversation: ConversationEngineBinding) -> bool:
        """Return whether this run binding matches the conversation engine binding."""
        return (
            self.engine_type == conversation.engine_type
            and self.engine_version == conversation.engine_version
        )


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Persisted conversation session metadata."""

    session_id: str
    owner_id: str
    binding: ConversationEngineBinding
    created_at: dt.datetime = field(default_factory=_utc_now)
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunStatus:
    """Owner-scoped runtime status snapshot for a run."""

    run_id: str
    session_id: str
    owner_id: str
    status: RunState
    binding: RunBinding
    latest_sequence: int = 0
    checkpoint_version: int = 0
    idempotency_key: str | None = None
    cancel_requested: bool = False
    error: str | None = None
    updated_at: dt.datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class SurfaceOp:
    """Lossless projection operation over an append-only event range."""

    op: Literal['replace'] = 'replace'
    start_seq: int = 0
    end_seq: int = 0
    summary: str = ''


@dataclass(frozen=True, slots=True)
class TurnEvent:
    """Durable, monotonically sequenced event belonging to a run."""

    event_id: str
    run_id: str
    session_id: str
    sequence: int
    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    created_at: dt.datetime = field(default_factory=_utc_now)
    surface_op: SurfaceOp | None = None


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Versioned recoverable run checkpoint bound to a specific RunBinding."""

    run_id: str
    session_id: str
    version: int
    sequence: int
    binding: RunBinding
    state: Mapping[str, Any] = field(default_factory=dict)
    created_at: dt.datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class EventPage:
    """Replay response including gap-detection and snapshot recovery cues."""

    events: tuple[TurnEvent, ...] = ()
    snapshot_required: bool = False
    gap_detected: bool = False
    snapshot: Checkpoint | RunStatus | Mapping[str, Any] | None = None
    next_after_sequence: int = 0


@dataclass(frozen=True, slots=True)
class ToolInvocationRecord:
    """Durable idempotency and quarantine record for a tool call."""

    invocation_key: str
    run_id: str
    call_id: str
    tool_name: str
    status: ToolInvocationStatus
    arguments_hash: str = ''
    idempotency_key: str | None = None
    result: Any = None
    error: str | None = None
    artifact_id: str | None = None
    created_at: dt.datetime = field(default_factory=_utc_now)
    updated_at: dt.datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LeaseRecord:
    """Single-owner execution lease with monotonic fencing token."""

    run_id: str
    owner_token: str
    fencing_token: int
    expires_at: dt.datetime


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    """Scoped persistent memory entry."""

    memory_id: str
    owner_id: str
    namespace: str
    key: str
    content: str
    tags: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    created_at: dt.datetime = field(default_factory=_utc_now)
    updated_at: dt.datetime = field(default_factory=_utc_now)
