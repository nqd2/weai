"""Session creation, listing, and run start HTTP endpoints."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, Header

from harness.seams.agent_loop import StartRunRequest
from harness.seams.types import ConversationEngineBinding, RunBinding
from harness.server.errors import raise_http_for_error, resolve_owner_id
from harness.server.schemas import (
    CreateRunRequest,
    CreateSessionRequest,
    ServerState,
    ensure_started,
    get_agent_loop,
    get_storage,
)
from harness.server.serializers import (
    list_persisted_sessions,
    parse_messages,
    serialize_run_status,
    serialize_session,
)


def build_sessions_router(state: ServerState) -> APIRouter:
    """Build APIRouter for /v1/sessions and /v1/sessions/{session_id}/runs endpoints."""
    router = APIRouter()

    @router.post('/v1/sessions', status_code=201)
    async def create_session(
        body: CreateSessionRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        req = body or CreateSessionRequest()
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        session_id = req.session_id or f'sess-{uuid.uuid4().hex[:12]}'
        binding = ConversationEngineBinding(engine_type=req.engine_type, engine_version=req.engine_version)
        try:
            record = await get_storage(state).create_or_get_session(
                session_id,
                owner_id=owner_id,
                binding=binding,
                metadata=req.metadata,
            )
        except Exception as exc:
            raise_http_for_error(exc)
        state.sessions[record.session_id] = record
        return serialize_session(record)

    @router.get('/v1/sessions')
    async def list_sessions(
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        records = await list_persisted_sessions(state, owner_id)
        return {'sessions': [serialize_session(rec) for rec in records]}

    @router.post('/v1/sessions/{session_id}/runs', status_code=202)
    async def start_run(
        session_id: str,
        body: CreateRunRequest,
        idempotency_key: str | None = Header(default=None, alias='Idempotency-Key'),
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        try:
            messages = parse_messages(body)
        except Exception as exc:
            raise_http_for_error(exc)

        if body.run_id:
            run_id = body.run_id
        elif idempotency_key:
            digest = hashlib.sha256(f'{owner_id}:{session_id}:{idempotency_key}'.encode()).hexdigest()[:16]
            run_id = f'run-{digest}'
        else:
            run_id = f'run-{uuid.uuid4().hex[:12]}'
        idem_key = idempotency_key or f'idem-{uuid.uuid4().hex}'
        binding = RunBinding(
            engine_type=body.engine_type,
            engine_version=body.engine_version,
            engine_run_id=body.engine_run_id or run_id,
            engine_thread_id=body.engine_thread_id or session_id,
            tool_contract_version=body.tool_contract_version,
            skill_snapshot_version=body.skill_snapshot_version,
        )
        start_req = StartRunRequest(
            run_id=run_id,
            session_id=session_id,
            owner_id=owner_id,
            messages=messages,
            idempotency_key=idem_key,
            binding=binding,
            model=body.model or state.default_model,
            metadata=body.metadata,
        )
        try:
            status = await get_agent_loop(state).start(start_req)
        except Exception as exc:
            raise_http_for_error(exc)
        return serialize_run_status(status)

    return router
