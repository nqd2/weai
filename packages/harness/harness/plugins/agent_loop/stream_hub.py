"""Durable event persistence, pub-sub waiter notification, and SSE replay streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any

from harness.plugins.agent_loop.config import _TERMINAL_OR_PAUSED_STATES
from harness.seams.storage import StorageService
from harness.seams.types import EventPage, TurnEvent

if TYPE_CHECKING:
    from harness.kernel.context import Context


class StreamHub:
    """Manages persist-before-publish run events and live stream waiters."""

    def __init__(self) -> None:
        self._stream_waiters: dict[str, set[asyncio.Event]] = {}

    def notify_waiters(self, run_id: str) -> None:
        """Wake all active stream subscribers waiting on new events for run_id."""
        for evt in list(self._stream_waiters.get(run_id, ())):
            evt.set()

    async def persist_and_publish(
        self,
        storage: StorageService,
        run_ctx: Context,
        *,
        run_id: str,
        session_id: str,
        kind: str,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnEvent:
        """Append event to durable storage before emitting on Cordis and waking stream waiters."""
        event = await storage.append_event(
            run_id,
            session_id=session_id,
            kind=kind,
            payload=payload,
        )
        run_ctx.events.emit('session/event', event)
        self.notify_waiters(run_id)
        return event

    async def stream(
        self,
        storage: StorageService,
        run_id: str,
        *,
        owner_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> AsyncIterator[TurnEvent | EventPage]:
        """Stream durable run events strictly after after_sequence with gap cues."""
        cursor = after_sequence
        waiter = asyncio.Event()
        self._stream_waiters.setdefault(run_id, set()).add(waiter)
        try:
            while True:
                waiter.clear()
                page = await storage.list_events(run_id, after_sequence=cursor, limit=limit, owner_id=owner_id)
                if page.gap_detected or page.snapshot_required:
                    yield page
                    return
                if page.events:
                    for event in page.events:
                        if event.sequence > cursor:
                            yield event
                            cursor = event.sequence
                    continue

                status = await storage.get_run_status(run_id, owner_id=owner_id)
                if status is None:
                    return
                if status.status in _TERMINAL_OR_PAUSED_STATES and cursor >= status.latest_sequence:
                    return
                await waiter.wait()
        finally:
            bucket = self._stream_waiters.get(run_id)
            if bucket is not None:
                bucket.discard(waiter)
                if not bucket:
                    self._stream_waiters.pop(run_id, None)
