"""Surface projection operations over the immutable event log."""

from __future__ import annotations

from typing import Any

from harness.seams.storage import SurfaceView
from harness.seams.types import TurnEvent
from sqlalchemy import select

from ...models import AgentEvent, AgentTurn
from .errors import RunNotFoundError
from .mappers import _event_to_turn_event, _is_shadowed


class SurfaceStorageMixin:
    """Lossless SurfaceOp projection method for WeAIPostgresStorageStore."""

    repository: Any

    async def project_surface(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> SurfaceView:
        """Apply lossless SurfaceOp replacements over the immutable event log."""
        if after_sequence < 0:
            raise ValueError('after_sequence must be >= 0')
        if limit < 1:
            raise ValueError('limit must be >= 1')
        async with self.repository._session_factory() as db:
            turn = await db.get(AgentTurn, run_id)
            if turn is None:
                raise RunNotFoundError(f'Run {run_id!r} not found')
            rows = await db.scalars(
                select(AgentEvent).where(AgentEvent.turn_id == run_id).order_by(AgentEvent.sequence.asc())
            )
            all_events = [_event_to_turn_event(r) for r in rows]
        replacements = [
            (ev.sequence, ev.surface_op)
            for ev in all_events
            if ev.surface_op is not None and ev.surface_op.op == 'replace'
        ]
        visible: list[TurnEvent] = []
        for ev in all_events:
            if ev.sequence <= after_sequence or _is_shadowed(ev.sequence, replacements):
                continue
            visible.append(ev)
            if len(visible) >= limit:
                break
        return SurfaceView(
            run_id=run_id,
            events=tuple(visible),
            replaced_ranges=tuple(op for _, op in replacements),
        )
