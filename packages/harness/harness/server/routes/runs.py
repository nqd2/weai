"""Run status, SSE streaming, cancel, and resume HTTP endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from harness.server.errors import parse_after_sequence, raise_http_for_error, resolve_owner_id
from harness.server.reconciliation import (
    build_resolution_dict,
    collect_reconciliations,
    handle_reconciliations,
)
from harness.server.schemas import (
    CancelRunRequest,
    ResumeRunRequest,
    ServerState,
    ensure_started,
    get_agent_loop,
)
from harness.server.serializers import serialize_run_status
from harness.server.sse import iter_sse_events


def build_runs_router(state: ServerState) -> APIRouter:
    """Build APIRouter for /v1/runs/{run_id} status, SSE events, cancel, and resume."""
    router = APIRouter()

    @router.get('/v1/runs/{run_id}')
    async def get_run_status(
        run_id: str,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        status = await get_agent_loop(state).get_status(run_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail=f'Run {run_id!r} not found')
        return serialize_run_status(status)

    @router.get('/v1/runs/{run_id}/events')
    async def stream_run_events(
        run_id: str,
        request: Request,
        after_sequence: int | None = Query(default=None, ge=0),
        last_event_id: str | None = Header(default=None, alias='Last-Event-ID'),
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> StreamingResponse:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        cursor = parse_after_sequence(after_sequence, last_event_id or request.headers.get('last-event-id'))
        agent_loop = get_agent_loop(state)
        status = await agent_loop.get_status(run_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail=f'Run {run_id!r} not found')

        return StreamingResponse(
            iter_sse_events(agent_loop, run_id, owner_id, cursor),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
                'X-Accel-Buffering': 'no',
            },
        )

    @router.post('/v1/runs/{run_id}/cancel')
    async def cancel_run(
        run_id: str,
        body: CancelRunRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        reason = body.reason if body is not None else ''
        try:
            status = await get_agent_loop(state).cancel(run_id, owner_id=owner_id, reason=reason)
        except Exception as exc:
            raise_http_for_error(exc)
        return serialize_run_status(status)

    @router.post('/v1/runs/{run_id}/resume')
    async def resume_run(
        run_id: str,
        body: ResumeRunRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        req = body or ResumeRunRequest()
        try:
            reconciliations = collect_reconciliations(req, owner_id)
            if reconciliations:
                reconciled_status = await handle_reconciliations(state, run_id, owner_id, reconciliations)
                if not req.resume_after_reconcile or reconciled_status.status == 'quarantined':
                    return serialize_run_status(reconciled_status)
            resolution = build_resolution_dict(req, owner_id)
            status = await get_agent_loop(state).resume(run_id, owner_id=owner_id, resolution=resolution)
        except Exception as exc:
            raise_http_for_error(exc)
        return serialize_run_status(status)

    return router
