"""Webhooks configuration and operations."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any
from weai.models.config import Config
from weai.retrieval.web.utils import validate_url
from weai.utils.webhook import post_webhook

from weai.events.catalog import (
    DEFAULT_WEBHOOK_ID,
    EVENT_CATALOG,
    EVENT_CATALOG_SET,
    EVENT_DEFINITIONS_BY_NAME,
    EVENT_WEBHOOKS_CONFIG_KEY,
    Event,
    LEGACY_WEBHOOK_CONFIG_KEY,
    event_name,
    log,
)


def normalize_event_webhook(webhook: dict[str, Any], *, create: bool = False) -> dict[str, Any]:
    now = int(time.time())
    webhook_id = str(webhook.get('id') or uuid.uuid4())
    url = str(webhook.get('url') or '').strip()

    events = [str(event).strip() for event in (webhook.get('events') or ['*']) if str(event).strip()]
    events = events or ['*']
    for event_filter in events:
        if event_filter == '*':
            continue
        if event_filter.endswith('.*'):
            prefix = event_filter[:-2]
            if prefix and any(event.startswith(f'{prefix}.') for event in EVENT_CATALOG):
                continue
            raise ValueError(f'Invalid event pattern: {event_filter}')
        if event_filter not in EVENT_CATALOG_SET:
            raise ValueError(f'Invalid event: {event_filter}')

    targets = normalize_event_targets(webhook.get('targets'))

    return {
        'id': webhook_id,
        'name': str(webhook.get('name') or ('Default webhook' if webhook_id == DEFAULT_WEBHOOK_ID else 'Webhook')),
        'url': url,
        'enabled': bool(webhook.get('enabled', True)),
        'events': events,
        'targets': targets,
        'created_at': int(webhook.get('created_at') or now),
        'updated_at': now if create or webhook.get('updated_at') is None else int(webhook.get('updated_at') or now),
    }


def normalize_event_targets(targets: Any) -> list[dict[str, str]] | None:
    if targets is None:
        return None
    if not isinstance(targets, list):
        raise ValueError('Invalid targets')

    normalized = []
    seen = set()
    for target in targets:
        if not isinstance(target, dict):
            raise ValueError('Invalid target')

        target_type = str(target.get('type') or '').strip()
        target_id = str(target.get('id') or '').strip()
        if target_type not in {'user', 'group'} or not target_id:
            raise ValueError('Invalid target')

        key = (target_type, target_id)
        if key in seen:
            continue

        normalized.append({'type': target_type, 'id': target_id})
        seen.add(key)

    return normalized


def event_filter_matches(webhook: dict[str, Any], event_name: str) -> bool:
    if not webhook.get('enabled', True):
        return False

    for event_filter in webhook.get('events') or ['*']:
        if event_filter == '*':
            return True
        if event_filter.endswith('.*') and event_name.startswith(f'{event_filter[:-2]}.'):
            return True
        if event_name == event_filter:
            return True
    return False


def event_user_ids(event: 'Event') -> set[str]:
    user_ids = set()
    actor = event.actor or {}
    subject = event.subject or {}
    data = event.data or {}

    if actor.get('id'):
        user_ids.add(str(actor['id']))

    if subject.get('type') == 'user' and subject.get('id'):
        user_ids.add(str(subject['id']))

    if data.get('user_id'):
        user_ids.add(str(data['user_id']))

    for user_id in data.get('user_ids') or []:
        if user_id:
            user_ids.add(str(user_id))

    return user_ids


async def event_target_matches(
    targets: list[dict[str, str]] | None,
    user_ids: set[str],
    user_group_ids: dict[str, set[str]] | None = None,
) -> bool:
    if targets is None:
        return True
    if not targets:
        return not user_ids
    if not user_ids:
        return False

    target_user_ids = {target['id'] for target in targets if target.get('type') == 'user'}
    if target_user_ids.intersection(user_ids):
        return True

    target_group_ids = {target['id'] for target in targets if target.get('type') == 'group'}
    if not target_group_ids:
        return False

    if user_group_ids is None:
        from weai.models.groups import Groups

        groups_by_user = await Groups.get_groups_by_member_ids(list(user_ids), include_inherited=True)
        user_group_ids = {user_id: {group.id for group in groups} for user_id, groups in groups_by_user.items()}

    return any(group_ids.intersection(target_group_ids) for group_ids in user_group_ids.values())


async def event_webhook_matches(webhook: dict[str, Any], event: 'Event') -> bool:
    if not event_filter_matches(webhook, event.event):
        return False

    return await event_target_matches(webhook.get('targets'), event_user_ids(event))


async def get_event_webhooks() -> list[dict[str, Any]]:
    webhooks = await Config.get(EVENT_WEBHOOKS_CONFIG_KEY, []) or []
    if not isinstance(webhooks, list):
        return []

    normalized = []
    for webhook in webhooks:
        if not isinstance(webhook, dict):
            continue
        try:
            normalized.append(normalize_event_webhook(webhook))
        except ValueError:
            log.exception('Invalid event webhook config skipped')
    return normalized


async def migrate_legacy_webhook_config() -> list[dict[str, Any]]:
    webhooks = await get_event_webhooks()
    if any(webhook.get('id') == DEFAULT_WEBHOOK_ID for webhook in webhooks):
        return webhooks

    now = int(time.time())
    legacy_url = await Config.get(LEGACY_WEBHOOK_CONFIG_KEY) or ''
    if not legacy_url:
        return webhooks

    webhooks = [
        {
            'id': DEFAULT_WEBHOOK_ID,
            'name': 'Default webhook',
            'url': legacy_url,
            'enabled': True,
            'events': ['*'],
            'targets': None,
            'created_at': now,
            'updated_at': now,
        },
        *webhooks,
    ]
    await Config.upsert({EVENT_WEBHOOKS_CONFIG_KEY: webhooks})
    return webhooks


async def upsert_event_webhook(webhook: dict[str, Any]) -> dict[str, Any]:
    webhooks = await get_event_webhooks()
    url = str(webhook.get('url') or '').strip()
    if url:
        validate_url(url)

    normalized = normalize_event_webhook(webhook, create=True)
    replaced = False
    next_webhooks = []

    for existing in webhooks:
        if existing.get('id') == normalized['id']:
            next_webhooks.append(
                {
                    **existing,
                    **normalized,
                    'created_at': existing.get('created_at') or normalized['created_at'],
                }
            )
            replaced = True
        else:
            next_webhooks.append(existing)

    if not replaced:
        next_webhooks.append(normalized)

    await Config.upsert({EVENT_WEBHOOKS_CONFIG_KEY: next_webhooks})
    return next(webhook for webhook in next_webhooks if webhook.get('id') == normalized['id'])


async def delete_event_webhook(webhook_id: str) -> bool:
    webhooks = await get_event_webhooks()
    next_webhooks = [webhook for webhook in webhooks if webhook.get('id') != webhook_id]
    if len(next_webhooks) == len(webhooks):
        return False

    values = {EVENT_WEBHOOKS_CONFIG_KEY: next_webhooks}
    if webhook_id == DEFAULT_WEBHOOK_ID:
        values[LEGACY_WEBHOOK_CONFIG_KEY] = ''

    await Config.upsert(values)
    return True


async def dispatch_webhook_event(app: Any, event: Event) -> None:
    name = getattr(getattr(app, 'state', None), 'WEAI_NAME', 'WeAI')
    subject = event.subject or {}
    subject_id = subject.get('id')
    definition = EVENT_DEFINITIONS_BY_NAME.get(event.event)
    message = event.message or (definition.message if definition else event.event)
    if subject_id:
        message = f'{message} ({subject_id})'

    for webhook in await get_event_webhooks():
        if not webhook.get('url') or not await event_webhook_matches(webhook, event):
            continue

        try:
            await post_webhook(
                name,
                webhook['url'],
                message,
                event.model_dump(),
                description=definition.description if definition else None,
            )
        except Exception:
            log.exception('Event webhook failed for %s', webhook.get('id'))


def schedule_webhook_dispatch(app: Any, event: Event) -> None:
    try:
        asyncio.create_task(dispatch_webhook_event(app, event))
    except RuntimeError:
        log.exception('Event webhook delivery could not be scheduled for %s', event.event)
