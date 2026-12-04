"""Bus configuration and operations."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any
from fastapi import Request
from weai.env import ENABLE_FUNCTIONS, VERSION

from weai.events.catalog import (
    EVENTS,
    Event,
    EventDefinition,
    MAX_STRING_LENGTH,
    SAFE_ACTOR_FIELDS,
    SENSITIVE_KEYS,
    event_name,
    log,
)
from weai.events.sinks import EVENT_SINKS


def _sensitive(key: Any) -> bool:
    normalized = str(key).lower().replace('-', '_')
    return (
        normalized in SENSITIVE_KEYS
        or normalized.endswith('_token')
        or normalized.endswith('_secret')
        or normalized.endswith('_api_key')
        or normalized.endswith('_key')
    )


def _sanitize(value: Any) -> Any:
    if hasattr(value, 'model_dump'):
        value = value.model_dump()

    if isinstance(value, dict):
        return {key: _sanitize(item) for key, item in value.items() if not _sensitive(key)}

    if isinstance(value, (list, tuple, set)):
        return [_sanitize(item) for item in value]

    if isinstance(value, str) and len(value) > MAX_STRING_LENGTH:
        return f'{value[:MAX_STRING_LENGTH]}...'

    return value


def _actor(actor: Any | None) -> dict[str, Any] | None:
    actor = _sanitize(actor)
    if not actor:
        return None

    get = actor.get if isinstance(actor, dict) else lambda key: getattr(actor, key, None)
    data = {field: get(field) for field in SAFE_ACTOR_FIELDS if get(field) is not None}
    if not data:
        return None

    data['type'] = get('type') or 'user'
    return data


def build_event(
    request: Request | None,
    event: EventDefinition | str,
    *,
    actor: Any | None = None,
    subject_id: Any | None = None,
    subject_type: str | None = None,
    source: str = 'api',
    data: dict | None = None,
    message: str | None = None,
    event_id: str | None = None,
) -> Event:
    event_name_value = event_name(event)
    app = request.app if request is not None else None
    parts = event_name_value.split('.')
    resource = '.'.join(parts[:-1])
    instance_id = getattr(getattr(app, 'state', None), 'instance_id', None)
    subject = (
        {'type': subject_type or resource, 'id': subject_id}
        if subject_id is not None or subject_type is not None
        else None
    )

    return Event(
        schema=VERSION,
        id=event_id or str(uuid.uuid4()),
        event=event_name_value,
        resource=resource,
        operation=parts[-1],
        created_at=int(time.time()),
        instance_id=instance_id,
        version=VERSION,
        source=source,
        actor=_actor(actor),
        subject=_sanitize(subject) if subject else None,
        data=_sanitize(data or {}),
        message=message,
    )


async def _dispatch_event(request, event_payload):
    for sink in EVENT_SINKS:
        try:
            await sink.handle_event(request, event_payload)
        except Exception:
            log.exception('Event sink failed for %s', event_payload.event)


async def publish_event(
    request: Request,
    event: EventDefinition | str | Event,
    *,
    actor: Any | None = None,
    subject_id: Any | None = None,
    subject_type: str | None = None,
    source: str = 'api',
    data: dict | None = None,
    message: str | None = None,
) -> None:
    """Deliver an event through the existing sinks. Call after committing source changes."""
    event_payload = (
        event
        if isinstance(event, Event)
        else build_event(
            request,
            event,
            actor=actor,
            subject_id=subject_id,
            subject_type=subject_type,
            source=source,
            data=data,
            message=message,
        )
    )
    await _dispatch_event(request, event_payload)


async def publish_model_provider_request_failed(
    request: Request,
    *,
    actor: Any | None,
    provider: str,
    base_url: str,
    status: int,
    requested_model: str | None = None,
    api_key: str | None = None,
    upstream_error: Any = None,
) -> None:
    error = upstream_error.get('error') if isinstance(upstream_error, dict) else upstream_error
    error_code = None
    if isinstance(error, dict):
        error_code = error.get('code') or error.get('type') or error.get('error_code')
        error = error.get('message') or error.get('detail') or error

    error_text = str(error or '')
    marker = f'{error_code or ""} {error_text}'.lower()
    error_type = (
        'model_not_found'
        if status == 404
        and any(value in marker for value in ('model_not_found', 'model not found', 'does not exist', 'no such model'))
        else 'authentication_failed'
        if status in (401, 403)
        else 'rate_limited'
        if status == 429
        else 'server_failed'
        if status >= 500
        else 'upstream_error'
    )

    # Server-log only; the upstream error body is otherwise invisible to admins
    # (event sinks require an event function or webhook to be configured).
    log.log(
        logging.ERROR if status >= 500 else logging.WARNING,
        'Upstream %s request failed: HTTP %d (%s) url=%s model=%s code=%s message=%s',
        provider,
        status,
        error_type,
        base_url,
        requested_model or '-',
        error_code or '-',
        error_text[:MAX_STRING_LENGTH] or '-',
    )

    data = {
        'error_type': error_type,
        'status': status,
        'provider': provider,
        'base_url': base_url,
    }
    if requested_model:
        data['requested_model'] = requested_model
    if api_key:
        data['api_key_suffix'] = f'...{api_key[-4:]}'
    if error_code:
        data['upstream_error_code'] = error_code
    if error:
        data['upstream_message'] = error

    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_REQUEST_FAILED,
        actor=actor,
        subject_id=requested_model,
        subject_type='model',
        data=data,
    )
