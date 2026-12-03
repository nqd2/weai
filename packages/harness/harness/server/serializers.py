"""Domain object serializers, secret redaction, and request message parsers."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from harness.bootstrap import HarnessApp
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.seams.types import (
    ChatMessage,
    Checkpoint,
    ConversationEngineBinding,
    RunBinding,
    RunStatus,
    SessionRecord,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    TurnEvent,
)
from harness.server.schemas import CreateRunRequest, ServerState, get_storage

_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'api_key', 'credential', 'authorization')


def format_dt(value: dt.datetime) -> str:
    """Format a datetime in UTC ISO-8601 format."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).isoformat()


def redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of a mapping with secret-looking keys redacted."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        lowered = str(key).lower()
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            out[str(key)] = '***REDACTED***'
        elif isinstance(value, Mapping):
            out[str(key)] = redact_mapping(value)
        else:
            out[str(key)] = value
    return out


def serialize_session(record: SessionRecord) -> dict[str, Any]:
    """Serialize a SessionRecord for HTTP JSON responses."""
    return {
        'session_id': record.session_id,
        'owner_id': record.owner_id,
        'binding': {
            'engine_type': record.binding.engine_type,
            'engine_version': record.binding.engine_version,
        },
        'created_at': format_dt(record.created_at),
        'metadata': dict(record.metadata),
    }


def serialize_run_binding(binding: RunBinding) -> dict[str, Any]:
    """Serialize a RunBinding for HTTP JSON responses."""
    return {
        'engine_type': binding.engine_type,
        'engine_version': binding.engine_version,
        'engine_run_id': binding.engine_run_id,
        'engine_thread_id': binding.engine_thread_id,
        'tool_contract_version': binding.tool_contract_version,
        'skill_snapshot_version': binding.skill_snapshot_version,
    }


def serialize_run_status(status: RunStatus) -> dict[str, Any]:
    """Serialize a RunStatus for HTTP JSON responses."""
    return {
        'run_id': status.run_id,
        'session_id': status.session_id,
        'owner_id': status.owner_id,
        'status': status.status,
        'binding': serialize_run_binding(status.binding),
        'latest_sequence': status.latest_sequence,
        'checkpoint_version': status.checkpoint_version,
        'idempotency_key': status.idempotency_key,
        'cancel_requested': status.cancel_requested,
        'error': status.error,
        'updated_at': format_dt(status.updated_at),
    }


def serialize_event(event: TurnEvent) -> dict[str, Any]:
    """Serialize a TurnEvent for SSE and JSON responses."""
    data: dict[str, Any] = {
        'event_id': event.event_id,
        'run_id': event.run_id,
        'session_id': event.session_id,
        'sequence': event.sequence,
        'kind': event.kind,
        'payload': dict(event.payload),
        'created_at': format_dt(event.created_at),
    }
    if event.surface_op is not None:
        data['surface_op'] = {
            'op': event.surface_op.op,
            'start_seq': event.surface_op.start_seq,
            'end_seq': event.surface_op.end_seq,
            'summary': event.surface_op.summary,
        }
    return data


def serialize_snapshot(snapshot: Checkpoint | RunStatus | Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Serialize a gap-recovery snapshot (RunStatus, Checkpoint, or mapping)."""
    if snapshot is None:
        return None
    if isinstance(snapshot, RunStatus):
        return {'type': 'run_status', **serialize_run_status(snapshot)}
    if isinstance(snapshot, Checkpoint):
        return {
            'type': 'checkpoint',
            'run_id': snapshot.run_id,
            'session_id': snapshot.session_id,
            'version': snapshot.version,
            'sequence': snapshot.sequence,
            'binding': serialize_run_binding(snapshot.binding),
            'state': dict(snapshot.state),
            'created_at': format_dt(snapshot.created_at),
        }
    return dict(snapshot)


def snapshot_sequence(snapshot: Checkpoint | RunStatus | Mapping[str, Any] | None, *, fallback: int) -> int:
    """Extract sequence number from a recovery snapshot, falling back when absent."""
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


def parse_block(raw: Mapping[str, Any]) -> Any:
    """Parse an inbound JSON block dictionary into a typed ContentBlock."""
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


def parse_messages(body: CreateRunRequest) -> tuple[ChatMessage, ...]:
    """Parse CreateRunRequest messages or prompt into typed ChatMessage objects."""
    if body.messages:
        parsed: list[ChatMessage] = []
        for item in body.messages:
            role = item.get('role', 'user')
            content = item.get('content', '')
            if isinstance(content, list):
                content = tuple(parse_block(b) for b in content)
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


def describe_mounted_plugins(harness_app: HarnessApp, owner_id: str) -> list[dict[str, Any]]:
    """Return active mounted plugins with secret values redacted."""
    creator = harness_app.ctx.try_get(CREATOR_MODE_SERVICE)
    if creator is not None:
        return creator.list_active_plugins(owner_id=owner_id)

    items: list[dict[str, Any]] = []
    for entry_id, fork in harness_app.mounted.items():
        plugin_obj = fork.plugin
        cfg = fork.config
        if isinstance(cfg, Mapping):
            redacted_cfg: Any = redact_mapping(cfg)
        elif hasattr(cfg, 'model_dump'):
            redacted_cfg = redact_mapping(cfg.model_dump())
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


async def list_persisted_sessions(state: ServerState, owner_id: str) -> list[SessionRecord]:
    """List owner-scoped sessions from StorageService or in-memory server state."""
    storage = get_storage(state)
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
