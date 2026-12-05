"""Payload sanitization, redaction, and idempotency helpers for AgentRuntime."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any

from fastapi import HTTPException

_SECRET_KEYS = {
    'api_key',
    'x_api_key',
    'authorization',
    'access_token',
    'refresh_token',
    'secret',
    'password',
    'cookie',
    'set_cookie',
}


def _chat_start_idempotency_key(
    chat_message_id: str | None, user_message_id: str | None, continuation_id: str | None = None
) -> str | None:
    stable_id = chat_message_id or user_message_id
    if not stable_id:
        return None
    value = f'chat:{stable_id}'
    if continuation_id:
        value += f':continue:{continuation_id}'
    if len(value) <= 255:
        return value
    return f'chat:sha256:{hashlib.sha256(value.encode("utf-8")).hexdigest()}'


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    if depth > 30:
        return '[omitted: maximum serialization depth exceeded]'
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if callable(value):
        return None
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = str(key)
            if name.lower().replace('-', '_') in _SECRET_KEYS or callable(item):
                continue
            cleaned = _json_safe(item, depth=depth + 1)
            if cleaned is not None:
                result[name] = cleaned
        return result
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth=depth + 1) for item in value if not callable(item)]
    if hasattr(value, 'model_dump'):
        return _json_safe(value.model_dump(mode='json'), depth=depth + 1)
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    return str(value)


def _latest_user_text(payload: dict) -> str:
    messages = payload.get('messages') or []
    for message in reversed(messages):
        if isinstance(message, dict) and message.get('role') == 'user':
            content = message.get('content') or ''
            if isinstance(content, list):
                return ' '.join(str(item.get('text') or '') for item in content if isinstance(item, dict))
            return str(content)
    return str(payload.get('user_message') or '')


def _initial_task_state(payload: dict, user_message_id: str | None) -> dict:
    return {
        'version': 1,
        'status': 'in_progress',
        'objective': _latest_user_text(payload),
        'completed_steps': [],
        'important_files': [],
        'decisions': [],
        'modified_files': [],
        'tests': [],
        'pending_actions': ['Complete the active chat turn'],
        'latest_user_message_id': user_message_id,
        'updated_at': dt.datetime.now(dt.UTC).isoformat(),
    }


def _error_payload(error: BaseException) -> dict:
    if isinstance(error, HTTPException):
        return {
            'code': 'http_error',
            'status_code': error.status_code,
            'message': str(error.detail)[:2000],
        }
    return {'code': 'agent_turn_failed', 'message': type(error).__name__}
