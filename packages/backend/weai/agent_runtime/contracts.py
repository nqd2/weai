"""Version-pinned conversation and run bindings for the canonical runtime."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import HTTPException

CURRENT_ENGINE_TYPE = 'weai.agent_runtime'
CURRENT_ENGINE_VERSION = 'v1'
HARNESS_ENGINE_TYPE = 'weai.harness'
HARNESS_ENGINE_VERSION = 'v1'

_ENGINE_ALIASES: dict[str, tuple[str, str]] = {
    '': (CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
    'default': (CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
    'agent_runtime': (CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
    'weai.agent_runtime': (CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
    'harness': (HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
    'weai.harness': (HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
}


@dataclass(frozen=True, slots=True)
class ConversationEngineBinding:
    engine_type: str = CURRENT_ENGINE_TYPE
    engine_version: str = CURRENT_ENGINE_VERSION

    def __post_init__(self) -> None:
        if not self.engine_type.strip() or not self.engine_version.strip():
            raise ValueError('engine_type and engine_version are required')

    @classmethod
    def from_session(cls, session: Any) -> ConversationEngineBinding:
        return cls(engine_type=session.engine_type, engine_version=session.engine_version)


@dataclass(frozen=True, slots=True)
class RunBinding:
    engine_type: str
    engine_version: str
    engine_run_id: str
    engine_thread_id: str
    tool_contract_version: str
    skill_snapshot_version: str

    @classmethod
    def from_records(cls, session: Any, turn: Any) -> RunBinding:
        conversation = ConversationEngineBinding.from_session(session)
        binding = cls(
            engine_type=turn.engine_type,
            engine_version=turn.engine_version,
            engine_run_id=turn.engine_run_id,
            engine_thread_id=turn.engine_thread_id,
            tool_contract_version=turn.tool_contract_version,
            skill_snapshot_version=turn.skill_snapshot_version,
        )
        if (
            binding.engine_type != conversation.engine_type
            or binding.engine_version != conversation.engine_version
            or binding.engine_thread_id != session.id
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    'code': 'runtime_binding_mismatch',
                    'message': 'A run cannot change the engine or thread bound to its conversation.',
                },
            )
        return binding

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def _normalize_requested_binding(
    engine_type: str | None = None,
    engine_version: str | None = None,
) -> ConversationEngineBinding:
    raw = (os.getenv('WEAI_AGENT_ENGINE', '') if engine_type is None else engine_type).strip().lower()
    resolved = _ENGINE_ALIASES.get(raw)
    if resolved is None:
        raise ValueError(f'Unsupported agent engine: {raw!r}')
    resolved_type, default_version = resolved
    return ConversationEngineBinding(
        engine_type=resolved_type,
        engine_version=(engine_version.strip() if engine_version and engine_version.strip() else default_version),
    )


def resolve_engine_binding(
    *,
    session: Any | None = None,
    existing_binding: ConversationEngineBinding | None = None,
    engine_type: str | None = None,
    engine_version: str | None = None,
    strict_existing: bool = False,
) -> ConversationEngineBinding:
    """Resolve immutable conversation engine binding without switching existing conversations."""
    pinned = existing_binding
    if pinned is None and session is not None:
        pinned = ConversationEngineBinding.from_session(session)

    if pinned is not None:
        if strict_existing and (engine_type is not None or engine_version is not None):
            requested = _normalize_requested_binding(engine_type=engine_type, engine_version=engine_version)
            if pinned != requested:
                raise HTTPException(
                    status_code=409,
                    detail={
                        'code': 'runtime_binding_mismatch',
                        'message': 'A conversation cannot switch execution engines after creation.',
                        'pinned': {'engine_type': pinned.engine_type, 'engine_version': pinned.engine_version},
                        'requested': {'engine_type': requested.engine_type, 'engine_version': requested.engine_version},
                    },
                )
        return pinned

    return _normalize_requested_binding(engine_type=engine_type, engine_version=engine_version)


def validate_checkpoint_binding(
    checkpoint: Any,
    expected_binding: ConversationEngineBinding | RunBinding,
) -> None:
    """Reject cross-engine checkpoint resume with HTTP 409 runtime_binding_mismatch."""
    raw_binding = None
    if isinstance(checkpoint, dict):
        raw_binding = checkpoint.get('run_binding') or checkpoint.get('binding')
    elif hasattr(checkpoint, 'data') and isinstance(checkpoint.data, dict):
        raw_binding = checkpoint.data.get('run_binding') or checkpoint.data.get('binding')
    elif hasattr(checkpoint, 'binding'):
        raw_binding = checkpoint.binding

    if raw_binding is None:
        return

    if isinstance(raw_binding, dict):
        cp_type = raw_binding.get('engine_type')
        cp_version = raw_binding.get('engine_version')
    else:
        cp_type = getattr(raw_binding, 'engine_type', None)
        cp_version = getattr(raw_binding, 'engine_version', None)

    if (cp_type and cp_type != expected_binding.engine_type) or (
        cp_version and cp_version != expected_binding.engine_version
    ):
        raise HTTPException(
            status_code=409,
            detail={
                'code': 'runtime_binding_mismatch',
                'message': 'Checkpoint cannot be resumed across execution engines.',
                'checkpoint_engine': {'engine_type': cp_type, 'engine_version': cp_version},
                'expected_engine': {
                    'engine_type': expected_binding.engine_type,
                    'engine_version': expected_binding.engine_version,
                },
            },
        )


def compute_run_snapshot_versions(payload: dict[str, Any]) -> tuple[str, str]:
    """Fingerprint the exact tools and system/developer instructions sent to a provider."""
    if not isinstance(payload, dict):
        raise ValueError('provider payload must be an object')
    messages = payload.get('messages')
    if not isinstance(messages, list):
        messages = []
    skill_snapshot = payload.get('skill_snapshots')
    if skill_snapshot is None:
        skill_snapshot = [
            {'role': message.get('role'), 'content': message.get('content')}
            for message in messages
            if isinstance(message, dict) and message.get('role') in {'system', 'developer'}
        ]
    tool_contract = {'tools': payload.get('tools') or [], 'functions': payload.get('functions') or []}

    def version(value: Any) -> str:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
        return f'sha256:{hashlib.sha256(serialized.encode("utf-8")).hexdigest()}'

    return version(tool_contract), version(skill_snapshot)
