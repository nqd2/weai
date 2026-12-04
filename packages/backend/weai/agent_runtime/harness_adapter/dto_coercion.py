"""Principal, message, run-status, snapshot, and start-request DTO mappers for WeAIHarnessEngine."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from harness.seams.agent_loop import StartRunRequest
from harness.seams.types import ChatMessage, Principal, RunBinding, RunStatus


def coerce_principal(user: Any, *, owner_id: str | None = None) -> Principal:
    """Coerce a WeAI user object, dict, or raw owner_id into a Harness Principal."""
    if isinstance(user, Principal):
        return user
    if isinstance(user, Mapping):
        uid = str(user.get('id') or owner_id or '')
        roles = tuple(str(r) for r in (user.get('roles') or ([user['role']] if user.get('role') else ())))
        groups = tuple(str(g) for g in (user.get('group_ids') or ()))
        scopes = tuple(str(s) for s in (user.get('scopes') or ()))
        meta = {k: v for k, v in user.items() if k not in {'id', 'role', 'roles', 'group_ids', 'scopes'}}
        return Principal(
            user_id=uid,
            roles=roles,
            group_ids=groups,
            tenant_id=user.get('tenant_id'),
            scopes=scopes,
            is_internal=bool(user.get('is_internal', False)),
            metadata=meta,
        )
    if user is not None:
        uid = str(getattr(user, 'id', owner_id or ''))
        role = getattr(user, 'role', None)
        roles = (str(role),) if role else ()
        return Principal(user_id=uid, roles=roles)
    if not owner_id:
        raise ValueError('owner_id or authenticated user is required')
    return Principal(user_id=owner_id)


def coerce_messages(messages: Sequence[Any] | None) -> tuple[ChatMessage, ...]:
    """Coerce raw message mappings or ChatMessage instances into a tuple of ChatMessage."""
    if not messages:
        return ()
    result: list[ChatMessage] = []
    for item in messages:
        if isinstance(item, ChatMessage):
            result.append(item)
        elif isinstance(item, Mapping):
            content = item.get('content', '')
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            result.append(
                ChatMessage(
                    role=str(item.get('role', 'user')),  # type: ignore[arg-type]
                    content=content,
                    name=item.get('name'),
                    metadata=dict(item.get('metadata') or {}),
                )
            )
    return tuple(result)


def run_status_to_dict(status: RunStatus, *, idempotent_replay: bool = False) -> dict[str, Any]:
    """Serialize a Harness RunStatus into WeAI's canonical status response dict."""
    payload: dict[str, Any] = {
        'turn_id': status.run_id,
        'run_id': status.run_id,
        'session_id': status.session_id,
        'owner_id': status.owner_id,
        'status': status.status,
        'cancel_requested': status.cancel_requested,
        'latest_sequence': status.latest_sequence,
        'checkpoint_version': status.checkpoint_version,
        'error': status.error,
        'conversation_binding': {
            'engine_type': status.binding.engine_type,
            'engine_version': status.binding.engine_version,
        },
        'run_binding': asdict(status.binding),
    }
    if idempotent_replay:
        payload['idempotent_replay'] = True
    return payload


def snapshot_to_dict(snapshot: Any) -> dict[str, Any] | None:
    """Serialize a RunStatus, Checkpoint, or Mapping snapshot into a plain dict."""
    if snapshot is None:
        return None
    if isinstance(snapshot, RunStatus):
        return run_status_to_dict(snapshot)
    if isinstance(snapshot, Mapping):
        return dict(snapshot)
    if hasattr(snapshot, 'version') and hasattr(snapshot, 'binding'):
        return {
            'run_id': snapshot.run_id,
            'session_id': snapshot.session_id,
            'version': snapshot.version,
            'sequence': snapshot.sequence,
            'binding': asdict(snapshot.binding),
            'state': dict(snapshot.state),
        }
    return None


def default_idempotency_key(
    *,
    session_id: str,
    chat_message_id: Any,
    user_message_id: Any,
    run_id: str,
) -> str:
    """Derive a deterministic idempotency key from session and message identifiers."""
    stable = chat_message_id or user_message_id
    if stable:
        raw = f'harness:{session_id}:{stable}'
        return raw if len(raw) <= 255 else f'harness:sha256:{hashlib.sha256(raw.encode("utf-8")).hexdigest()}'
    return f'harness:{run_id}'


def build_start_request(
    kwargs: Mapping[str, Any],
    *,
    engine_type: str,
    engine_version: str,
) -> StartRunRequest:
    """Assemble a StartRunRequest from WeAI engine start keyword arguments."""
    user = kwargs.get('user')
    user_id = getattr(user, 'id', '') or (user.get('id') if isinstance(user, Mapping) else '')
    owner_id = str(kwargs.get('owner_id') or user_id)
    if not owner_id:
        raise ValueError('owner_id is required to start a harness run')
    chat_id = kwargs.get('chat_id')
    session_id = str(kwargs.get('session_id') or chat_id or uuid.uuid4())
    run_id = str(kwargs.get('run_id') or kwargs.get('turn_id') or uuid.uuid4())
    request_payload = kwargs.get('request_payload') if isinstance(kwargs.get('request_payload'), Mapping) else {}
    raw_messages = kwargs.get('messages') or request_payload.get('messages') or ()
    messages = coerce_messages(raw_messages)
    meta = dict(kwargs.get('metadata') or {})
    if chat_id and 'chat_id' not in meta:
        meta['chat_id'] = chat_id
    if kwargs.get('chat_message_id') and 'message_id' not in meta:
        meta['message_id'] = kwargs['chat_message_id']
    idem = str(
        kwargs.get('idempotency_key')
        or default_idempotency_key(
            session_id=session_id,
            chat_message_id=kwargs.get('chat_message_id'),
            user_message_id=kwargs.get('user_message_id'),
            run_id=run_id,
        )
    )
    binding = RunBinding(
        engine_type=engine_type,
        engine_version=engine_version,
        engine_run_id=run_id,
        engine_thread_id=session_id,
        tool_contract_version=str(kwargs.get('tool_contract_version', 'auto')),
        skill_snapshot_version=str(kwargs.get('skill_snapshot_version', 'auto')),
    )
    return StartRunRequest(
        run_id=run_id,
        session_id=session_id,
        owner_id=owner_id,
        messages=messages,
        idempotency_key=idem,
        binding=binding,
        model=kwargs.get('model_id') or kwargs.get('model') or request_payload.get('model'),
        metadata=meta,
    )
