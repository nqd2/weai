"""SSE frame formatting and deduplicated gap-aware event streaming."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any

from harness.seams.agent_loop import AgentLoopService
from harness.seams.types import EventPage, TurnEvent
from harness.server.serializers import serialize_event, serialize_snapshot, snapshot_sequence


def format_sse_frame(*, event_id: str, event_name: str, data: Mapping[str, Any]) -> str:
    """Encode an SSE frame with id, event, and compact JSON data."""
    encoded = json.dumps(dict(data), ensure_ascii=False, separators=(',', ':'), default=str)
    return f'id: {event_id}\nevent: {event_name}\ndata: {encoded}\n\n'


async def iter_sse_events(
    agent_loop: AgentLoopService,
    run_id: str,
    owner_id: str,
    after_sequence: int,
) -> AsyncIterator[str]:
    """Stream deduplicated SSE frames from AgentLoopService with snapshot gap recovery."""
    last_emitted_seq = after_sequence
    seen_sequences: set[int] = set()
    async for item in agent_loop.stream(run_id, owner_id=owner_id, after_sequence=after_sequence):
        if isinstance(item, TurnEvent):
            if item.sequence <= last_emitted_seq or item.sequence in seen_sequences:
                continue
            last_emitted_seq = item.sequence
            seen_sequences.add(item.sequence)
            yield format_sse_frame(
                event_id=str(item.sequence),
                event_name=item.kind,
                data=serialize_event(item),
            )
            continue
        if isinstance(item, EventPage):
            for ev in item.events:
                if ev.sequence <= last_emitted_seq or ev.sequence in seen_sequences:
                    continue
                last_emitted_seq = ev.sequence
                seen_sequences.add(ev.sequence)
                yield format_sse_frame(
                    event_id=str(ev.sequence),
                    event_name=ev.kind,
                    data=serialize_event(ev),
                )
            if item.snapshot_required or item.gap_detected:
                snap_seq = snapshot_sequence(item.snapshot, fallback=last_emitted_seq)
                frame_id = str(max(last_emitted_seq, snap_seq))
                yield format_sse_frame(
                    event_id=frame_id,
                    event_name='snapshot_required',
                    data={
                        'snapshot_required': item.snapshot_required,
                        'gap_detected': item.gap_detected,
                        'next_after_sequence': item.next_after_sequence,
                        'snapshot': serialize_snapshot(item.snapshot),
                    },
                )
