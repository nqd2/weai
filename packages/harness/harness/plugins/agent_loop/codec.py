"""Serialization codec, contract hashing, and checkpoint persistence for agent_loop."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from harness.plugins.agent_loop.config import _HARD_MAX_PREP_CHARS, RunExecutionState
from harness.plugins.models import deterministic_dumps
from harness.seams.agent_loop import StartRunRequest
from harness.seams.approval import ApprovalResolution
from harness.seams.storage import StorageService
from harness.seams.tools import ToolDefinition
from harness.seams.types import (
    ArtifactRef,
    ChatMessage,
    Checkpoint,
    ContentBlock,
    RunBinding,
    RunStatus,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
)


def sha256_json(value: Any) -> str:
    """Return a sha256-prefixed digest of deterministically serialized JSON."""
    return f'sha256:{hashlib.sha256(deterministic_dumps(value).encode("utf-8")).hexdigest()}'


def serialize_block(block: ContentBlock) -> dict[str, Any]:
    """Serialize a typed ContentBlock into a JSON-compatible dictionary."""
    if isinstance(block, TextBlock):
        return {'type': 'text', 'text': block.text}
    if isinstance(block, ThinkingBlock):
        return {'type': 'thinking', 'thinking': block.thinking, 'signature': block.signature}
    if isinstance(block, ToolCallBlock):
        return {'type': 'tool_call', 'call_id': block.call_id, 'name': block.name, 'arguments': dict(block.arguments)}
    data: dict[str, Any] = {
        'type': 'tool_result',
        'call_id': block.call_id,
        'name': block.name,
        'content': block.content if isinstance(block.content, str) else [serialize_block(b) for b in block.content],
        'is_error': block.is_error,
    }
    if block.artifact_ref is not None:
        data['artifact_ref'] = {
            'artifact_id': block.artifact_ref.artifact_id,
            'sha256': block.artifact_ref.sha256,
            'size_bytes': block.artifact_ref.size_bytes,
            'owner_id': block.artifact_ref.owner_id,
            'content_type': block.artifact_ref.content_type,
        }
    return data


def deserialize_block(raw: Mapping[str, Any]) -> ContentBlock:
    """Deserialize a raw dictionary into a typed ContentBlock."""
    btype = raw.get('type')
    if btype == 'text':
        return TextBlock(text=str(raw.get('text', '')))
    if btype == 'thinking':
        return ThinkingBlock(thinking=str(raw.get('thinking', '')), signature=raw.get('signature'))
    if btype == 'tool_call':
        return ToolCallBlock(
            call_id=str(raw['call_id']),
            name=str(raw['name']),
            arguments=dict(raw.get('arguments') or {}),
        )
    content = raw.get('content', '')
    if isinstance(content, list):
        content = tuple(deserialize_block(item) for item in content)
    art_raw = raw.get('artifact_ref')
    art_ref = (
        ArtifactRef(
            artifact_id=str(art_raw['artifact_id']),
            sha256=str(art_raw['sha256']),
            size_bytes=int(art_raw['size_bytes']),
            owner_id=str(art_raw['owner_id']),
            content_type=str(art_raw.get('content_type', 'text/plain; charset=utf-8')),
        )
        if isinstance(art_raw, Mapping)
        else None
    )
    return ToolResultBlock(
        call_id=str(raw['call_id']),
        name=str(raw['name']),
        content=content,
        is_error=bool(raw.get('is_error', False)),
        artifact_ref=art_ref,
    )


def serialize_message(msg: ChatMessage) -> dict[str, Any]:
    """Serialize a ChatMessage into a JSON-compatible dictionary."""
    content: Any = msg.content if isinstance(msg.content, str) else [serialize_block(b) for b in msg.content]
    return {'role': msg.role, 'content': content, 'name': msg.name, 'metadata': dict(msg.metadata)}


def deserialize_message(raw: Mapping[str, Any]) -> ChatMessage:
    """Deserialize a raw dictionary into a ChatMessage."""
    content = raw.get('content', '')
    if isinstance(content, list):
        content = tuple(deserialize_block(item) for item in content)
    return ChatMessage(
        role=raw['role'],
        content=content,
        name=raw.get('name'),
        metadata=dict(raw.get('metadata') or {}),
    )


def tool_def_to_schema(defn: ToolDefinition) -> dict[str, Any]:
    """Convert a ToolDefinition into a plain schema dictionary for pre-step hooks."""
    return {
        'name': defn.name,
        'description': defn.description,
        'parameters': dict(defn.parameters_schema),
        'read_only': defn.read_only,
        'idempotent': defn.idempotent,
        'requires_approval': defn.requires_approval,
    }


def compute_contract_versions(
    *,
    tools: Sequence[ToolDefinition],
    messages: Sequence[ChatMessage],
    skill_versions: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Compute SHA-256 tool_contract_version and skill_snapshot_version digests."""
    tool_payload = [
        {
            'name': t.name,
            'description': t.description,
            'parameters_schema': dict(t.parameters_schema),
            'read_only': t.read_only,
            'idempotent': t.idempotent,
            'requires_approval': t.requires_approval,
        }
        for t in sorted(tools, key=lambda item: item.name)
    ]
    sys_payload = [
        serialize_message(m) for m in messages if m.role in ('system', 'developer')
    ]
    skill_payload = {'instructions': sys_payload, 'pinned_skills': dict(skill_versions or {})}
    return sha256_json(tool_payload), sha256_json(skill_payload)


def compute_request_hash(request: StartRunRequest, binding: RunBinding) -> str:
    """Compute canonical SHA-256 request hash for run idempotency verification."""
    return sha256_json(
        {
            'session_id': request.session_id,
            'owner_id': request.owner_id,
            'model': request.model,
            'binding': {
                'engine_type': binding.engine_type,
                'engine_version': binding.engine_version,
                'engine_thread_id': binding.engine_thread_id,
                'tool_contract_version': binding.tool_contract_version,
                'skill_snapshot_version': binding.skill_snapshot_version,
            },
            'messages': [serialize_message(m) for m in request.messages],
            'metadata': dict(request.metadata),
        }
    )


def build_remaining_budget_chars(messages: Sequence[ChatMessage]) -> int:
    """Compute bounded per-tool output character budget from current message history."""
    used = sum(len(deterministic_dumps(serialize_message(m))) for m in messages)
    return max(1_000, min(24_000, (_HARD_MAX_PREP_CHARS - used) // 2))


def extract_approvals(resolution: Mapping[str, Any] | None, paused_call_id: str | None) -> dict[str, Any]:
    """Extract per-call approval resolutions from a resume payload."""
    if not resolution:
        return {}
    approvals: dict[str, Any] = {}
    raw_map = resolution.get('approvals') or resolution.get('approval_resolutions')
    if isinstance(raw_map, Mapping):
        for cid, val in raw_map.items():
            approvals[str(cid)] = val
    target_id = resolution.get('call_id') or paused_call_id
    if target_id and 'approved' in resolution:
        approvals[str(target_id)] = ApprovalResolution(
            request_id=str(resolution.get('request_id', target_id)),
            approved=bool(resolution['approved']),
            approver_id=str(resolution.get('approver_id', 'principal')),
            reason=str(resolution.get('reason', '')),
        )
    return approvals


def restore_state_from_checkpoint(
    current: RunStatus,
    checkpoint: Checkpoint | None,
    resolution: Mapping[str, Any] | None,
    *,
    default_model: str,
) -> RunExecutionState:
    """Reconstruct RunExecutionState from a saved checkpoint and optional resume payload."""
    cp_state = dict(checkpoint.state) if checkpoint is not None else {}
    messages = [deserialize_message(m) for m in cp_state.get('messages', ())]
    pending = [
        ToolCallBlock(
            call_id=str(tc['call_id']),
            name=str(tc['name']),
            arguments=dict(tc.get('arguments') or {}),
        )
        for tc in cp_state.get('pending_tool_calls', ())
    ]
    completed_results = [
        deserialize_block(item) for item in cp_state.get('completed_step_results', ())
    ]
    paused_call_id = cp_state.get('paused_call_id')
    approvals = extract_approvals(resolution, paused_call_id)

    if current.status == 'waiting_user_input' and paused_call_id:
        pending = [tc for tc in pending if tc.call_id != paused_call_id]
        answer = ''
        if resolution:
            answer = str(resolution.get('answer', resolution.get('input', resolution.get('text', ''))))
        completed_results.append(
            ToolResultBlock(call_id=str(paused_call_id), name='ask_user', content=answer, is_error=False)
        )
        if not pending:
            messages.append(ChatMessage(role='tool', content=tuple(completed_results)))
            completed_results = []

    return RunExecutionState(
        run_id=current.run_id,
        session_id=current.session_id,
        owner_id=current.owner_id,
        binding=current.binding,
        model=str(cp_state.get('model') or default_model),
        messages=messages,
        step=int(cp_state.get('step', 0)),
        checkpoint_version=current.checkpoint_version,
        metadata=dict(cp_state.get('metadata') or {}),
        pending_tool_calls=pending,
        completed_step_results=[r for r in completed_results if isinstance(r, ToolResultBlock)],
        approvals=approvals,
        turn_seq_ranges=[tuple(pair) for pair in cp_state.get('turn_seq_ranges', ())],  # type: ignore[misc]
    )


async def save_checkpoint(
    storage: StorageService,
    state: RunExecutionState,
    *,
    paused_call_id: str | None = None,
    paused_reason: str | None = None,
) -> Checkpoint:
    """Persist an incremented versioned checkpoint for the active run state."""
    status = await storage.get_run_status(state.run_id)
    seq = status.latest_sequence if status is not None else 0
    state.checkpoint_version += 1
    cp = Checkpoint(
        run_id=state.run_id,
        session_id=state.session_id,
        version=state.checkpoint_version,
        sequence=seq,
        binding=state.binding,
        state={
            'model': state.model,
            'step': state.step,
            'messages': [serialize_message(m) for m in state.messages],
            'pending_tool_calls': [
                {'call_id': tc.call_id, 'name': tc.name, 'arguments': dict(tc.arguments)}
                for tc in state.pending_tool_calls
            ],
            'completed_step_results': [serialize_block(r) for r in state.completed_step_results],
            'paused_call_id': paused_call_id,
            'paused_reason': paused_reason,
            'metadata': dict(state.metadata),
            'turn_seq_ranges': [list(pair) for pair in state.turn_seq_ranges],
        },
    )
    return await storage.save_checkpoint(cp)
