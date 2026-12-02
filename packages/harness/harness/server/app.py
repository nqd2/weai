"""FastAPI runtime server exposing the canonical harness session, run, SSE, and plugin endpoints."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NoReturn

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from harness.bootstrap import HarnessApp
from harness.config.loader import resolve_4_layers, resolve_config
from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, PluginEntry, ProfileSpec, ResolvedConfig
from harness.plugins.agent_loop import RunStateConflictError
from harness.plugins.creator_mode import CREATOR_MODE_SERVICE
from harness.plugins.models import assert_not_ollama
from harness.plugins.storage_sqlite import (
    BindingMismatchError,
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    SessionNotFoundError,
    StorageAccessError,
)
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.model import MODEL_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import (
    ChatMessage,
    Checkpoint,
    ConversationEngineBinding,
    EventPage,
    RunBinding,
    RunStatus,
    SessionRecord,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    TurnEvent,
)

_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'api_key', 'credential', 'authorization')


class CreateSessionRequest(BaseModel):
    """Request body for POST /v1/sessions."""

    model_config = ConfigDict(extra='forbid')

    session_id: str | None = None
    engine_type: str = 'harness.loop'
    engine_version: str = 'v1'
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreateRunRequest(BaseModel):
    """Request body for POST /v1/sessions/{session_id}/runs."""

    model_config = ConfigDict(extra='forbid')

    run_id: str | None = None
    messages: list[dict[str, Any]] = Field(default_factory=list)
    prompt: str | None = None
    model: str | None = None
    engine_type: str = 'harness.loop'
    engine_version: str = 'v1'
    engine_run_id: str | None = None
    engine_thread_id: str | None = None
    tool_contract_version: str = 'auto'
    skill_snapshot_version: str = 'auto'
    metadata: dict[str, Any] = Field(default_factory=dict)


class CancelRunRequest(BaseModel):
    """Optional request body for POST /v1/runs/{run_id}/cancel."""

    model_config = ConfigDict(extra='forbid')

    reason: str = ''


class ReconcileInvocationPayload(BaseModel):
    """Payload to reconcile a single quarantined tool invocation."""

    model_config = ConfigDict(extra='forbid')

    invocation_key: str | None = None
    call_id: str | None = None
    resolution: Literal['completed', 'failed']
    result: Any = None
    error: str | None = None
    reconciled_by: str | None = None


class ResumeRunRequest(BaseModel):
    """Request body for POST /v1/runs/{run_id}/resume."""

    model_config = ConfigDict(extra='allow')

    approved: bool | None = None
    call_id: str | None = None
    request_id: str | None = None
    approver_id: str | None = None
    reason: str = ''
    approvals: dict[str, Any] | None = None
    answer: str | None = None
    input: str | None = None
    text: str | None = None
    reconcile: ReconcileInvocationPayload | list[ReconcileInvocationPayload] | None = None
    invocation_key: str | None = None
    reconciliation_resolution: Literal['completed', 'failed'] | None = None
    result: Any = None
    error: str | None = None
    resume_after_reconcile: bool = True
    resolution: dict[str, Any] | None = None


class ReloadPluginsRequest(BaseModel):
    """Optional request body for POST /v1/plugins/reload."""

    model_config = ConfigDict(extra='forbid')

    patch: dict[str, Any] | None = None


@dataclass
class _ServerState:
    """Mutable server runtime state bound onto FastAPI app.state."""

    harness_app: HarnessApp
    default_owner_id: str
    default_model: str | None
    sessions: dict[str, SessionRecord] = field(default_factory=dict)


def _format_dt(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).isoformat()


def _redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        lowered = str(key).lower()
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            out[str(key)] = '***REDACTED***'
        elif isinstance(value, Mapping):
            out[str(key)] = _redact_mapping(value)
        else:
            out[str(key)] = value
    return out


def _serialize_session(record: SessionRecord) -> dict[str, Any]:
    return {
        'session_id': record.session_id,
        'owner_id': record.owner_id,
        'binding': {
            'engine_type': record.binding.engine_type,
            'engine_version': record.binding.engine_version,
        },
        'created_at': _format_dt(record.created_at),
        'metadata': dict(record.metadata),
    }


def _serialize_run_binding(binding: RunBinding) -> dict[str, Any]:
    return {
        'engine_type': binding.engine_type,
        'engine_version': binding.engine_version,
        'engine_run_id': binding.engine_run_id,
        'engine_thread_id': binding.engine_thread_id,
        'tool_contract_version': binding.tool_contract_version,
        'skill_snapshot_version': binding.skill_snapshot_version,
    }


def _serialize_run_status(status: RunStatus) -> dict[str, Any]:
    return {
        'run_id': status.run_id,
        'session_id': status.session_id,
        'owner_id': status.owner_id,
        'status': status.status,
        'binding': _serialize_run_binding(status.binding),
        'latest_sequence': status.latest_sequence,
        'checkpoint_version': status.checkpoint_version,
        'idempotency_key': status.idempotency_key,
        'cancel_requested': status.cancel_requested,
        'error': status.error,
        'updated_at': _format_dt(status.updated_at),
    }


def _serialize_event(event: TurnEvent) -> dict[str, Any]:
    data: dict[str, Any] = {
        'event_id': event.event_id,
        'run_id': event.run_id,
        'session_id': event.session_id,
        'sequence': event.sequence,
        'kind': event.kind,
        'payload': dict(event.payload),
        'created_at': _format_dt(event.created_at),
    }
    if event.surface_op is not None:
        data['surface_op'] = {
            'op': event.surface_op.op,
            'start_seq': event.surface_op.start_seq,
            'end_seq': event.surface_op.end_seq,
            'summary': event.surface_op.summary,
        }
    return data


def _serialize_snapshot(snapshot: Checkpoint | RunStatus | Mapping[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    if isinstance(snapshot, RunStatus):
        return {'type': 'run_status', **_serialize_run_status(snapshot)}
    if isinstance(snapshot, Checkpoint):
        return {
            'type': 'checkpoint',
            'run_id': snapshot.run_id,
            'session_id': snapshot.session_id,
            'version': snapshot.version,
            'sequence': snapshot.sequence,
            'binding': _serialize_run_binding(snapshot.binding),
            'state': dict(snapshot.state),
            'created_at': _format_dt(snapshot.created_at),
        }
    return dict(snapshot)


def _snapshot_sequence(snapshot: Checkpoint | RunStatus | Mapping[str, Any] | None, *, fallback: int) -> int:
    if isinstance(snapshot, Checkpoint):
        return snapshot.sequence
    if isinstance(snapshot, RunStatus):
        return snapshot.latest_sequence
    if isinstance(snapshot, Mapping):
        raw = snapshot.get('sequence', snapshot.get('latest_sequence', fallback))
        try:
            return int(raw)
        except (TypeError, ValueError):
            return fallback
    return fallback


def _format_sse_frame(*, event_id: str, event_name: str, data: Mapping[str, Any]) -> str:
    encoded = json.dumps(dict(data), ensure_ascii=False, separators=(',', ':'), default=str)
    return f'id: {event_id}\nevent: {event_name}\ndata: {encoded}\n\n'


def _parse_block(raw: Mapping[str, Any]) -> Any:
    btype = raw.get('type')
    if btype == 'text':
        return TextBlock(text=str(raw.get('text', '')))
    if btype == 'thinking':
        return ThinkingBlock(thinking=str(raw.get('thinking', '')), signature=raw.get('signature'))
    if btype == 'tool_call':
        return ToolCallBlock(
            call_id=str(raw.get('call_id', '')),
            name=str(raw.get('name', '')),
            arguments=dict(raw.get('arguments') or {}),
        )
    if btype == 'tool_result':
        return ToolResultBlock(
            call_id=str(raw.get('call_id', '')),
            name=str(raw.get('name', '')),
            content=raw.get('content', ''),
            is_error=bool(raw.get('is_error', False)),
        )
    raise ValueError(f'Unsupported content block type: {btype!r}')


def _parse_messages(body: CreateRunRequest) -> tuple[ChatMessage, ...]:
    if body.messages:
        parsed: list[ChatMessage] = []
        for item in body.messages:
            role = item.get('role', 'user')
            content = item.get('content', '')
            if isinstance(content, list):
                content = tuple(_parse_block(b) for b in content)
            parsed.append(
                ChatMessage(
                    role=role,
                    content=content,
                    name=item.get('name'),
                    metadata=dict(item.get('metadata') or {}),
                )
            )
        return tuple(parsed)
    if body.prompt is not None:
        return (ChatMessage(role='user', content=body.prompt),)
    raise ValueError('Either messages or prompt must be provided')


def _raise_http_for_error(exc: Exception) -> NoReturn:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, (KeyError, SessionNotFoundError, RunNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (PermissionError, StorageAccessError)):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            BindingMismatchError,
            IdempotencyConflictError,
            QuarantinedInvocationError,
            RunStateConflictError,
        ),
    ):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=str(exc)) from exc


def _resolve_owner_id(x_harness_owner: str | None, default_owner_id: str) -> str:
    if x_harness_owner and x_harness_owner.strip():
        return x_harness_owner.strip()
    return default_owner_id


def _parse_after_sequence(after_sequence: int | None, last_event_id: str | None) -> int:
    parsed_last = 0
    if last_event_id is not None and last_event_id.strip():
        try:
            parsed_last = int(last_event_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail='Invalid Last-Event-ID header') from exc
        if parsed_last < 0:
            raise HTTPException(status_code=400, detail='Last-Event-ID must be >= 0')
    return max(after_sequence or 0, parsed_last)


def _choose_model_entry(model: str | None) -> PluginEntry:
    chosen = model
    anthropic_key = os.environ.get('ANTHROPIC_API_KEY', '')
    openai_key = os.environ.get('OPENAI_API_KEY', '')
    use_anthropic = bool(
        (chosen and chosen.lower().startswith('claude'))
        or (not chosen and anthropic_key and not openai_key)
    )
    if use_anthropic:
        return PluginEntry(
            entry_id='model',
            plugin='harness.model_anthropic',
            enabled=True,
            config={
                'api_key': anthropic_key,
                'default_model': chosen or 'claude-sonnet-4-20250514',
            },
        )
    return PluginEntry(
        entry_id='model',
        plugin='harness.model_openai',
        enabled=True,
        config={
            'api_key': openai_key,
            'base_url': os.environ.get('OPENAI_BASE_URL') or None,
            'default_model': chosen or 'gpt-4o-mini',
        },
    )


def _build_workspace_entries(base: ResolvedConfig, workspace: Path) -> list[PluginEntry]:
    ws_root = workspace.resolve()
    entries: list[PluginEntry] = []
    exec_entry = base.get_entry('execution')
    if exec_entry is not None and exec_entry.enabled:
        cfg = dict(exec_entry.config)
        cfg['root'] = str(ws_root)
        entries.append(PluginEntry(entry_id='execution', plugin=exec_entry.plugin, enabled=True, config=cfg))

    storage_entry = base.get_entry('storage')
    if storage_entry is not None and storage_entry.enabled and storage_entry.plugin == 'harness.storage_sqlite':
        db_raw = str(storage_entry.config.get('db_path', '.harness/state.db'))
        if db_raw != ':memory:' and not Path(db_raw).is_absolute():
            cfg = dict(storage_entry.config)
            cfg['db_path'] = str(ws_root / db_raw)
            entries.append(PluginEntry(entry_id='storage', plugin=storage_entry.plugin, enabled=True, config=cfg))

    art_entry = base.get_entry('artifacts')
    if art_entry is not None and art_entry.enabled and art_entry.plugin == 'harness.artifacts_local':
        art_raw = str(art_entry.config.get('root_dir', '.harness/artifacts'))
        if not Path(art_raw).is_absolute():
            cfg = dict(art_entry.config)
            cfg['root_dir'] = str(ws_root / art_raw)
            entries.append(PluginEntry(entry_id='artifacts', plugin=art_entry.plugin, enabled=True, config=cfg))

    return entries


def build_configured_harness_app(
    *,
    profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = 'local_coding',
    user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
    registry: ConfigRegistry | None = None,
    workspace: str | Path | None = None,
    model: str | None = None,
) -> HarnessApp:
    """Resolve 4 config layers with optional workspace/model overrides and construct HarnessApp."""
    if model:
        assert_not_ollama(model=model)
    base = resolve_4_layers(profile=profile, user_patch=user_patch, runtime_overlay=runtime_overlay)
    overrides: list[PluginEntry] = []
    if workspace is not None:
        overrides.extend(_build_workspace_entries(base, Path(workspace)))
    if model:
        loop_entry = base.get_entry('agent_loop')
        if loop_entry is not None and loop_entry.enabled:
            cfg = dict(loop_entry.config)
            cfg['default_model'] = model
            overrides.append(PluginEntry(entry_id='agent_loop', plugin=loop_entry.plugin, enabled=True, config=cfg))

    has_model_plugin = any(
        entry.enabled and (entry.plugin.startswith('harness.model_') or entry.plugin == 'weai.provider_gateway')
        for entry in base.plugins
    )
    if not has_model_plugin:
        overrides.append(_choose_model_entry(model))

    if not overrides:
        return HarnessApp(base, registry=registry)

    base_spec = ProfileSpec(
        name=base.profile_name,
        execution_mode=base.execution_mode,
        allow_code_plugins=base.allow_code_plugins,
        plugins=list(base.plugins),
        settings=dict(base.settings),
    )
    overlay = PatchLayer(layer='runtime_overlay', name='runtime-overrides', plugins=overrides)
    final = resolve_config([base_spec, overlay])
    return HarnessApp(final, registry=registry)


async def _ensure_started(state: _ServerState) -> None:
    if not state.harness_app._started:
        await state.harness_app.start()


def _get_storage(state: _ServerState) -> StorageService:
    return state.harness_app.ctx.get(STORAGE_SERVICE)


def _get_agent_loop(state: _ServerState) -> AgentLoopService:
    return state.harness_app.ctx.get(AGENT_LOOP_SERVICE)


async def _list_persisted_sessions(state: _ServerState, owner_id: str) -> list[SessionRecord]:
    storage = _get_storage(state)
    if hasattr(storage, 'list_sessions'):
        records = await storage.list_sessions(owner_id=owner_id)
        return list(records)
    if hasattr(storage, '_ensure_conn') and hasattr(storage, '_fetchall'):
        conn = await storage._ensure_conn()
        rows = await storage._fetchall(
            conn,
            'SELECT * FROM sessions WHERE owner_id = ? ORDER BY created_at DESC',
            (owner_id,),
        )
        return [
            SessionRecord(
                session_id=row['session_id'],
                owner_id=row['owner_id'],
                binding=ConversationEngineBinding(
                    engine_type=row['engine_type'],
                    engine_version=row['engine_version'],
                ),
                created_at=dt.datetime.fromisoformat(row['created_at']),
                metadata=json.loads(row['metadata_json'] or '{}'),
            )
            for row in rows
        ]
    return [rec for rec in state.sessions.values() if rec.owner_id == owner_id]


def _collect_reconciliations(body: ResumeRunRequest, owner_id: str) -> list[ReconcileInvocationPayload]:
    items: list[ReconcileInvocationPayload] = []
    if body.reconcile is not None:
        if isinstance(body.reconcile, list):
            items.extend(body.reconcile)
        else:
            items.append(body.reconcile)
    if body.reconciliation_resolution is not None:
        items.append(
            ReconcileInvocationPayload(
                invocation_key=body.invocation_key,
                call_id=body.call_id,
                resolution=body.reconciliation_resolution,
                result=body.result,
                error=body.error,
                reconciled_by=owner_id,
            )
        )
    return items


def _build_resolution_dict(body: ResumeRunRequest, owner_id: str) -> dict[str, Any]:
    if body.resolution is not None:
        res = dict(body.resolution)
        if 'approved' in res and 'approver_id' not in res:
            res['approver_id'] = owner_id
        return res
    res = {}
    if body.approved is not None:
        res['approved'] = body.approved
        res['approver_id'] = body.approver_id or owner_id
        res['reason'] = body.reason
        if body.request_id is not None:
            res['request_id'] = body.request_id
    if body.call_id is not None:
        res['call_id'] = body.call_id
    if body.approvals is not None:
        res['approvals'] = dict(body.approvals)
    if body.answer is not None:
        res['answer'] = body.answer
    elif body.input is not None:
        res['input'] = body.input
    elif body.text is not None:
        res['text'] = body.text
    return res


def _describe_mounted_plugins(harness_app: HarnessApp, owner_id: str) -> list[dict[str, Any]]:
    creator = harness_app.ctx.try_get(CREATOR_MODE_SERVICE)
    if creator is not None:
        return creator.list_active_plugins(owner_id=owner_id)

    items: list[dict[str, Any]] = []
    for entry_id, fork in harness_app.mounted.items():
        plugin_obj = fork.plugin
        cfg = fork.config
        if isinstance(cfg, Mapping):
            redacted_cfg: Any = _redact_mapping(cfg)
        elif hasattr(cfg, 'model_dump'):
            redacted_cfg = _redact_mapping(cfg.model_dump())
        else:
            redacted_cfg = cfg
        items.append(
            {
                'entry_id': entry_id,
                'name': fork.name,
                'plugin_name': getattr(plugin_obj, 'name', type(plugin_obj).__name__),
                'plugin_class': type(plugin_obj).__name__,
                'active': fork.active,
                'disposed': fork.disposed,
                'config': redacted_cfg,
            }
        )
    return items


async def _find_quarantined_invocation_keys(storage: StorageService, run_id: str) -> list[str]:
    if hasattr(storage, '_ensure_conn') and hasattr(storage, '_fetchall'):
        conn = await storage._ensure_conn()
        rows = await storage._fetchall(
            conn,
            "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown'",
            (run_id,),
        )
        return [str(row['invocation_key']) for row in rows]
    return []


async def _handle_reconciliations(
    state: _ServerState,
    run_id: str,
    owner_id: str,
    reconciliations: list[ReconcileInvocationPayload],
) -> RunStatus:
    storage = _get_storage(state)
    agent_loop = _get_agent_loop(state)
    status = await agent_loop.get_status(run_id, owner_id=owner_id)
    if status is None:
        raise KeyError(f'Run {run_id!r} not found')

    for item in reconciliations:
        inv_key = item.invocation_key
        if not inv_key and item.call_id:
            inv_key = f'{run_id}:{item.call_id}'
        if not inv_key:
            quarantined = await _find_quarantined_invocation_keys(storage, run_id)
            if len(quarantined) == 1:
                inv_key = quarantined[0]
            else:
                raise ValueError('invocation_key or call_id is required to reconcile a quarantined invocation')
        await storage.reconcile_tool_invocation(
            inv_key,
            resolution=item.resolution,
            result=item.result,
            error=item.error,
            reconciled_by=item.reconciled_by or owner_id,
        )
    updated = await agent_loop.get_status(run_id, owner_id=owner_id)
    assert updated is not None
    return updated


async def _iter_sse_events(
    agent_loop: AgentLoopService,
    run_id: str,
    owner_id: str,
    after_sequence: int,
) -> AsyncIterator[str]:
    last_emitted_seq = after_sequence
    seen_sequences: set[int] = set()
    async for item in agent_loop.stream(run_id, owner_id=owner_id, after_sequence=after_sequence):
        if isinstance(item, TurnEvent):
            if item.sequence <= last_emitted_seq or item.sequence in seen_sequences:
                continue
            last_emitted_seq = item.sequence
            seen_sequences.add(item.sequence)
            yield _format_sse_frame(
                event_id=str(item.sequence),
                event_name=item.kind,
                data=_serialize_event(item),
            )
            continue
        if isinstance(item, EventPage):
            for ev in item.events:
                if ev.sequence <= last_emitted_seq or ev.sequence in seen_sequences:
                    continue
                last_emitted_seq = ev.sequence
                seen_sequences.add(ev.sequence)
                yield _format_sse_frame(
                    event_id=str(ev.sequence),
                    event_name=ev.kind,
                    data=_serialize_event(ev),
                )
            if item.snapshot_required or item.gap_detected:
                snap_seq = _snapshot_sequence(item.snapshot, fallback=last_emitted_seq)
                frame_id = str(max(last_emitted_seq, snap_seq))
                yield _format_sse_frame(
                    event_id=frame_id,
                    event_name='snapshot_required',
                    data={
                        'snapshot_required': item.snapshot_required,
                        'gap_detected': item.gap_detected,
                        'next_after_sequence': item.next_after_sequence,
                        'snapshot': _serialize_snapshot(item.snapshot),
                    },
                )


def _register_session_and_run_routes(fastapi_app: FastAPI, state: _ServerState) -> None:
    @fastapi_app.post('/v1/sessions', status_code=201)
    async def create_session(
        body: CreateSessionRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        req = body or CreateSessionRequest()
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        session_id = req.session_id or f'sess-{uuid.uuid4().hex[:12]}'
        binding = ConversationEngineBinding(engine_type=req.engine_type, engine_version=req.engine_version)
        try:
            record = await _get_storage(state).create_or_get_session(
                session_id,
                owner_id=owner_id,
                binding=binding,
                metadata=req.metadata,
            )
        except Exception as exc:
            _raise_http_for_error(exc)
        state.sessions[record.session_id] = record
        return _serialize_session(record)

    @fastapi_app.get('/v1/sessions')
    async def list_sessions(
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        records = await _list_persisted_sessions(state, owner_id)
        return {'sessions': [_serialize_session(rec) for rec in records]}

    @fastapi_app.post('/v1/sessions/{session_id}/runs', status_code=202)
    async def start_run(
        session_id: str,
        body: CreateRunRequest,
        idempotency_key: str | None = Header(default=None, alias='Idempotency-Key'),
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        try:
            messages = _parse_messages(body)
        except Exception as exc:
            _raise_http_for_error(exc)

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
            status = await _get_agent_loop(state).start(start_req)
        except Exception as exc:
            _raise_http_for_error(exc)
        return _serialize_run_status(status)


def _register_run_status_and_sse_routes(fastapi_app: FastAPI, state: _ServerState) -> None:
    @fastapi_app.get('/v1/runs/{run_id}')
    async def get_run_status(
        run_id: str,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        status = await _get_agent_loop(state).get_status(run_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail=f'Run {run_id!r} not found')
        return _serialize_run_status(status)

    @fastapi_app.get('/v1/runs/{run_id}/events')
    async def stream_run_events(
        run_id: str,
        request: Request,
        after_sequence: int | None = Query(default=None, ge=0),
        last_event_id: str | None = Header(default=None, alias='Last-Event-ID'),
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> StreamingResponse:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        cursor = _parse_after_sequence(after_sequence, last_event_id or request.headers.get('last-event-id'))
        agent_loop = _get_agent_loop(state)
        status = await agent_loop.get_status(run_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail=f'Run {run_id!r} not found')

        return StreamingResponse(
            _iter_sse_events(agent_loop, run_id, owner_id, cursor),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
                'X-Accel-Buffering': 'no',
            },
        )


def _register_run_action_routes(fastapi_app: FastAPI, state: _ServerState) -> None:
    @fastapi_app.post('/v1/runs/{run_id}/cancel')
    async def cancel_run(
        run_id: str,
        body: CancelRunRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        reason = body.reason if body is not None else ''
        try:
            status = await _get_agent_loop(state).cancel(run_id, owner_id=owner_id, reason=reason)
        except Exception as exc:
            _raise_http_for_error(exc)
        return _serialize_run_status(status)

    @fastapi_app.post('/v1/runs/{run_id}/resume')
    async def resume_run(
        run_id: str,
        body: ResumeRunRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        req = body or ResumeRunRequest()
        try:
            reconciliations = _collect_reconciliations(req, owner_id)
            if reconciliations:
                reconciled_status = await _handle_reconciliations(state, run_id, owner_id, reconciliations)
                if not req.resume_after_reconcile or reconciled_status.status == 'quarantined':
                    return _serialize_run_status(reconciled_status)
            resolution = _build_resolution_dict(req, owner_id)
            status = await _get_agent_loop(state).resume(run_id, owner_id=owner_id, resolution=resolution)
        except Exception as exc:
            _raise_http_for_error(exc)
        return _serialize_run_status(status)


def _register_plugin_routes(fastapi_app: FastAPI, state: _ServerState) -> None:
    @fastapi_app.get('/v1/plugins')
    async def list_plugins(
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        resolved = state.harness_app.resolved
        return {
            'profile': resolved.profile_name,
            'execution_mode': resolved.execution_mode,
            'allow_code_plugins': resolved.allow_code_plugins,
            'plugins': _describe_mounted_plugins(state.harness_app, owner_id),
        }

    @fastapi_app.post('/v1/plugins/reload')
    async def reload_plugins(
        body: ReloadPluginsRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await _ensure_started(state)
        owner_id = _resolve_owner_id(x_harness_owner, state.default_owner_id)
        patch_result: dict[str, Any] | None = None
        skills_reloaded = False

        try:
            if body is not None and body.patch is not None:
                creator = state.harness_app.ctx.try_get(CREATOR_MODE_SERVICE)
                if creator is None:
                    raise HTTPException(status_code=400, detail='CreatorModeService is not mounted for live patching')
                patch_result = await creator.apply_profile_patch(body.patch)

            skill_service = state.harness_app.ctx.try_get(SKILL_SERVICE)
            if skill_service is not None and hasattr(skill_service, 'reload'):
                await skill_service.reload()
                skills_reloaded = True
        except Exception as exc:
            _raise_http_for_error(exc)

        return {
            'reloaded': True,
            'skills_reloaded': skills_reloaded,
            'patch': patch_result,
            'plugins': _describe_mounted_plugins(state.harness_app, owner_id),
        }


def create_app(
    *,
    app: HarnessApp | None = None,
    profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = 'local_coding',
    user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
    registry: ConfigRegistry | None = None,
    workspace: str | Path | None = None,
    default_owner_id: str = 'local-user',
    default_model: str | None = None,
) -> FastAPI:
    """Create a FastAPI application exposing the canonical harness runtime HTTP/SSE contract."""
    if app is not None:
        harness_app = app
    else:
        harness_app = build_configured_harness_app(
            profile=profile,
            user_patch=user_patch,
            runtime_overlay=runtime_overlay,
            registry=registry,
            workspace=workspace,
            model=default_model,
        )

    if default_model:
        assert_not_ollama(model=default_model)

    state = _ServerState(
        harness_app=harness_app,
        default_owner_id=default_owner_id,
        default_model=default_model,
    )

    @asynccontextmanager
    async def lifespan(_fastapi_app: FastAPI) -> AsyncIterator[None]:
        started_here = not harness_app._started
        if started_here:
            await harness_app.start()
        try:
            yield
        finally:
            if started_here:
                await harness_app.close()

    fastapi_app = FastAPI(title='Mini-Hermes Harness Runtime', version='0.1.0', lifespan=lifespan)
    fastapi_app.state.harness_state = state
    fastapi_app.state.harness_app = harness_app
    # Ensure MODEL_SERVICE check stays clean for callers inspecting state
    _ = MODEL_SERVICE

    _register_session_and_run_routes(fastapi_app, state)
    _register_run_status_and_sse_routes(fastapi_app, state)
    _register_run_action_routes(fastapi_app, state)
    _register_plugin_routes(fastapi_app, state)
    return fastapi_app
