"""Agent turn replay, status, and cancellation routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from weai.constants import ERROR_MESSAGES
from weai.utils.auth import get_verified_user

router = APIRouter()


@router.get('/api/v1/agent/turns/{turn_id}/events')
async def get_agent_turn_events(
    turn_id: str,
    after_sequence: int = 0,
    limit: int = 200,
    user=Depends(get_verified_user),
):
    """Replay durable lifecycle events for a turn owned by the authenticated user."""
    from weai.agent_runtime.runtime import AgentRuntime

    repository = AgentRuntime.configured().repository
    turn = await repository.get_owned_turn(turn_id, owner_id=user.id)
    if turn is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    page = await AgentRuntime.configured().stream(
        turn_id, owner_id=user.id, after_sequence=after_sequence, limit=limit
    )
    events = page['events']
    return {
        'turn_id': turn_id,
        'status': turn.status,
        'first_available_sequence': page['first_available_sequence'],
        'latest_sequence': page['latest_sequence'],
        'next_after_sequence': page['next_after_sequence'],
        'has_more': page['has_more'],
        'gap_detected': page['gap_detected'],
        'snapshot_required': page['snapshot_required'],
        'snapshot': page.get('snapshot'),
        'events': [
            {
                'id': event.id,
                'sequence': event.sequence,
                'type': event.event_type,
                'payload': event.payload,
                'created_at': event.created_at.isoformat(),
                'published_at': event.published_at.isoformat() if event.published_at else None,
            }
            for event in events
        ],
    }


@router.get('/api/v1/agent/turns/{turn_id}')
async def get_agent_turn_status(turn_id: str, user=Depends(get_verified_user)):
    from weai.agent_runtime.runtime import AgentRuntime

    return await AgentRuntime.configured().get_status(turn_id, owner_id=user.id)


@router.post('/api/v1/agent/turns/{turn_id}/cancel')
async def cancel_agent_turn(turn_id: str, user=Depends(get_verified_user)):
    from weai.agent_runtime.runtime import AgentRuntime

    return await AgentRuntime.configured().cancel(turn_id, owner_id=user.id)
