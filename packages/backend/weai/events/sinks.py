"""Sinks configuration and operations."""

from __future__ import annotations

import asyncio
from typing import Any
from fastapi import Request

from weai.events.catalog import EVENTS, Event, NOTIFICATION_EVENTS, log
from weai.events.webhooks import schedule_webhook_dispatch


class WebhookEventSink:
    async def handle_event(self, request: Request, event: Event) -> None:
        schedule_webhook_dispatch(request.app, event)


def schedule_notification_dispatch(app: Any, event: Event) -> None:
    try:
        from weai.utils.notifications import dispatch_notification_event

        asyncio.create_task(dispatch_notification_event(app, event))
    except RuntimeError:
        log.exception('Notification delivery could not be scheduled for %s', event.event)


class NotificationEventSink:
    async def handle_event(self, request: Request, event: Event) -> None:
        if event.event in NOTIFICATION_EVENTS:
            schedule_notification_dispatch(request.app, event)


class SocketSessionEventSink:
    async def handle_event(self, request: Request, event: Event) -> None:
        from weai.socket.chat_handlers import refresh_chat_access

        if event.event in {
            EVENTS.FOLDER_ACCESS_UPDATED.name,
            EVENTS.FOLDER_UPDATED.name,
            EVENTS.FOLDER_PARENT_UPDATED.name,
            EVENTS.FOLDER_DELETED.name,
            EVENTS.CHAT_DELETED_ALL.name,
        }:
            await refresh_chat_access()
        elif event.event in {
            EVENTS.CHAT_FOLDER_UPDATED.name,
            EVENTS.CHAT_DELETED.name,
            EVENTS.CHAT_ARCHIVED.name,
        }:
            subject = event.subject or {}
            # User-scoped events (archive all, unshare all) recheck every chat.
            await refresh_chat_access(subject.get('id') if subject.get('type') == 'chat' else None)

        if event.event not in {EVENTS.USER_DELETED.name, EVENTS.USER_ROLE_UPDATED.name}:
            return

        subject = event.subject or {}
        if subject.get('type') != 'user' or not subject.get('id'):
            return

        from weai.socket.sessions import disconnect_user_sessions

        await disconnect_user_sessions(str(subject['id']))


EVENT_SINKS = [SocketSessionEventSink(), WebhookEventSink(), NotificationEventSink()]
