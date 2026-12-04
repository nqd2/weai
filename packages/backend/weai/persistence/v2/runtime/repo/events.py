"""Durable event log and replay paging for V2AgentRepository."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import WeAIRun, WeAIRunEvent

from .common import to_uuid


class V2EventRepoMixin:
    """Append-before-publish durable events and watermark-bounded replay paging."""

    async def append_event(
        self,
        run_id: str | uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        *,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIRunEvent:
        """Appends a monotonically sequenced durable event to ar_run_events before publish."""
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1
                now = utcnow()
                run.updated_at = now

                event_record = WeAIRunEvent(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    sequence=seq,
                    event_type=str(event_type)[:64],
                    payload_json=dict(payload or {}),
                    created_at=now,
                )
                db.add(event_record)
                await db.commit()
                return event_record

    async def mark_event_published(self, event_id: str | uuid.UUID) -> None:
        e_uuid = to_uuid(event_id, "event")
        async with self._session_factory() as db:
            ev = await db.get(WeAIRunEvent, e_uuid)
            if ev is not None:
                updated_payload = dict(ev.payload_json or {})
                updated_payload["_published_at"] = utcnow().isoformat()
                ev.payload_json = updated_payload
                await db.commit()

    async def list_events(
        self,
        run_id: str | uuid.UUID,
        *,
        after_sequence: int = 0,
    ) -> list[WeAIRunEvent]:
        r_uuid = to_uuid(run_id, "run")
        async with self._session_factory() as db:
            stmt = (
                select(WeAIRunEvent)
                .where(WeAIRunEvent.run_id == r_uuid, WeAIRunEvent.sequence > int(after_sequence))
                .order_by(WeAIRunEvent.sequence.asc())
            )
            res = await db.execute(stmt)
            return list(res.scalars().all())

    async def get_event_page(
        self,
        run_id: str | uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Reads a watermark-bounded replay page and detects any sequence gaps."""
        r_uuid = to_uuid(run_id, "run")
        cursor = max(0, int(after_sequence))
        page_limit = max(1, min(int(limit), 1000))

        async with self._session_factory() as db:
            run = await db.get(WeAIRun, r_uuid)
            if run is None:
                raise HTTPException(status_code=404, detail="Agent run not found.")

            latest_sequence = max(0, int(run.next_event_sequence) - 1)
            stmt = (
                select(WeAIRunEvent)
                .where(
                    WeAIRunEvent.run_id == r_uuid,
                    WeAIRunEvent.sequence > cursor,
                    WeAIRunEvent.sequence <= latest_sequence,
                )
                .order_by(WeAIRunEvent.sequence.asc())
                .limit(page_limit + 1)
            )
            rows = list((await db.scalars(stmt)).all())

        has_more = len(rows) > page_limit
        events = rows[:page_limit]

        gap_detected = False
        expected = cursor + 1
        if not events:
            if cursor < latest_sequence:
                gap_detected = True
                has_more = True
        else:
            for ev in events:
                if ev.sequence != expected:
                    gap_detected = True
                expected = ev.sequence + 1

        next_after_sequence = events[-1].sequence if events else cursor
        if not has_more and events and events[-1].sequence < latest_sequence:
            has_more = True

        oversized_marker = any(
            isinstance(ev.payload_json, dict) and ev.payload_json.get("snapshot_required") is True
            for ev in events
        )
        snapshot_required = gap_detected or oversized_marker

        return {
            "run_id": str(r_uuid),
            "events": events,
            "after_sequence": cursor,
            "next_after_sequence": next_after_sequence,
            "latest_sequence": latest_sequence,
            "has_more": has_more,
            "gap_detected": gap_detected,
            "snapshot_required": snapshot_required,
        }
