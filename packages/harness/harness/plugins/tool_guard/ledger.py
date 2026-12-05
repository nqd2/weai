"""Durable tool invocation ledger claim, replay, failure, and quarantine helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from typing import Any

import httpx

from harness.plugins.tool_guard.config import ToolOutcomeUnknownError
from harness.seams.artifacts import ArtifactService
from harness.seams.storage import StorageService
from harness.seams.tools import ToolDefinition, ToolExecutionContext
from harness.seams.types import ToolInvocationRecord, ToolResultBlock


def canonical_args_hash(arguments: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 digest of tool call arguments."""
    payload = json.dumps(dict(arguments), ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def is_uncertain_failure(exc: BaseException, definition: ToolDefinition) -> bool:
    """Return True when a non-idempotent tool failure leaves external side effects uncertain."""
    if isinstance(exc, ToolOutcomeUnknownError) or bool(getattr(exc, 'uncertain', False)):
        return True
    if definition.idempotent:
        return False
    return isinstance(
        exc,
        (
            TimeoutError,
            asyncio.TimeoutError,
            ConnectionError,
            BrokenPipeError,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    )


async def claim_or_replay(
    storage: StorageService | None,
    artifacts: ArtifactService | None,
    name: str,
    arguments: Mapping[str, Any],
    ctx: ToolExecutionContext,
) -> ToolInvocationRecord | ToolResultBlock | None:
    """Claim a durable invocation record or replay a previously completed/failed/quarantined result."""
    if storage is None:
        return None
    args_hash = canonical_args_hash(arguments)
    record = await storage.claim_tool_invocation(
        ctx.run_id,
        call_id=ctx.call_id,
        tool_name=name,
        arguments_hash=args_hash,
        idempotency_key=ctx.metadata.get('idempotency_key'),
    )
    if record.status == 'completed':
        artifact_ref = None
        if record.artifact_id and artifacts is not None:
            artifact_ref = await artifacts.get_ref(record.artifact_id, owner_id=ctx.principal.user_id)
        content = '' if record.result is None else str(record.result)
        return ToolResultBlock(
            call_id=ctx.call_id,
            name=name,
            content=content,
            is_error=False,
            artifact_ref=artifact_ref,
        )
    if record.status == 'failed':
        return ToolResultBlock(
            call_id=ctx.call_id,
            name=name,
            content=record.error or 'Tool invocation previously failed',
            is_error=True,
        )
    if record.status == 'outcome_unknown':
        raise ToolOutcomeUnknownError(
            record.error or f'Tool invocation {record.invocation_key!r} is quarantined (outcome_unknown)',
            invocation_key=record.invocation_key,
        )
    return record


async def handle_execution_error(
    storage: StorageService | None,
    call_id: str,
    name: str,
    definition: ToolDefinition,
    exc: Exception,
    record: ToolInvocationRecord | None,
) -> ToolResultBlock:
    """Record tool failure or quarantine uncertain side effects in the durable ledger."""
    uncertain = is_uncertain_failure(exc, definition)
    if storage is not None and record is not None:
        await storage.fail_tool_invocation(
            record.invocation_key,
            error=str(exc),
            uncertain=uncertain,
        )
    if uncertain:
        raise ToolOutcomeUnknownError(
            f'Quarantined uncertain failure for {name}: {exc}',
            invocation_key=record.invocation_key if record else None,
        ) from exc
    return ToolResultBlock(
        call_id=call_id,
        name=name,
        content=f'Tool error ({type(exc).__name__}): {exc}',
        is_error=True,
    )
