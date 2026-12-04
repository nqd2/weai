"""Tool invocation ledger, failure quarantine, and reconciliation for V2AgentRepository."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import (
    WeAIRun,
    WeAIRunEvent,
    WeAIToolInvocation,
)

from .common import _same_json_value, canonical_parameters_hash, to_uuid


class V2ToolLedgerRepoMixin:
    """Durable tool ledger deduplication, completions, failure quarantine, and reconciliation."""

    async def has_quarantined_tools(self, run_id: str | uuid.UUID) -> bool:
        r_uuid = to_uuid(run_id, "run")
        async with self._session_factory() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(WeAIToolInvocation)
                .where(
                    WeAIToolInvocation.run_id == r_uuid,
                    or_quarantined := (WeAIToolInvocation.quarantined.is_(True) | (WeAIToolInvocation.status == "unknown")),
                )
            )
            return bool(count and count > 0)

    async def begin_tool_call(
        self,
        run_id: str | uuid.UUID,
        *,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        idempotency_key: str | None = None,
        retry_safe: bool = False,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> tuple[WeAIToolInvocation, bool]:
        """Records or deduplicates a tool invocation in ar_tool_invocations."""
        r_uuid = to_uuid(run_id, "run")
        idem_key = idempotency_key or f"{r_uuid}:{call_id}"
        param_hash = canonical_parameters_hash(arguments)

        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

                stmt_existing = select(WeAIToolInvocation).where(
                    WeAIToolInvocation.run_id == r_uuid,
                    (WeAIToolInvocation.call_id == call_id) | (WeAIToolInvocation.idempotency_key == idem_key),
                ).with_for_update()
                existing = await db.scalar(stmt_existing)

                stored_args = {
                    "arguments": arguments,
                    "_meta": {"retry_safe": bool(retry_safe)},
                }

                if existing is not None:
                    existing_args = (existing.arguments_json or {}).get("arguments", existing.arguments_json)
                    if existing.tool_name != tool_name or not _same_json_value(existing_args, arguments):
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "tool_idempotency_conflict",
                                "message": "Tool call_id or idempotency_key reused with different tool or arguments.",
                            },
                        )
                    if existing.quarantined or existing.status == "unknown":
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "EXTERNAL_OUTCOME_UNKNOWN",
                                "message": "Tool invocation outcome is unknown and quarantined for reconciliation.",
                            },
                        )
                    if existing.status in ("completed", "succeeded", "running"):
                        return existing, False
                    if existing.status == "pending" and retry_safe:
                        existing.status = "running"
                        await db.commit()
                        return existing, True
                    return existing, False

                now = utcnow()
                invocation = WeAIToolInvocation(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    call_id=str(call_id),
                    tool_name=str(tool_name),
                    idempotency_key=str(idem_key),
                    parameters_hash=param_hash,
                    arguments_json=stored_args,
                    status="running",
                    quarantined=False,
                    quarantine_reason=None,
                    result_excerpt=None,
                    artifact_id=None,
                    created_at=now,
                )
                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1
                ev = WeAIRunEvent(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    sequence=seq,
                    event_type="tool.started",
                    payload_json={
                        "call_id": call_id,
                        "tool_name": tool_name,
                        "idempotency_key": idem_key,
                        "retry_safe": bool(retry_safe),
                    },
                    created_at=now,
                )
                db.add(invocation)
                db.add(ev)
                await db.commit()
                return invocation, True

    async def complete_tool_call(
        self,
        run_id: str | uuid.UUID,
        call_id: str,
        result_data: Any,
        *,
        artifact_id: str | uuid.UUID | None = None,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIToolInvocation:
        """Marks a tool invocation completed and appends tool.completed event."""
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

                inv = await db.scalar(
                    select(WeAIToolInvocation)
                    .where(WeAIToolInvocation.run_id == r_uuid, WeAIToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise HTTPException(status_code=404, detail="Tool invocation not found.")

                now = utcnow()
                excerpt = (
                    result_data
                    if isinstance(result_data, str)
                    else json.dumps(result_data, ensure_ascii=False, default=str)
                )
                inv.status = "completed"
                inv.result_excerpt = excerpt[:8192]
                inv.artifact_id = to_uuid(artifact_id, "artifact") if artifact_id else None
                inv.completed_at = now

                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1
                ev = WeAIRunEvent(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    sequence=seq,
                    event_type="tool.completed",
                    payload_json={
                        "call_id": call_id,
                        "tool_name": inv.tool_name,
                        "artifact_id": str(inv.artifact_id) if inv.artifact_id else None,
                    },
                    created_at=now,
                )
                db.add(ev)
                await db.commit()
                return inv

    async def fail_tool_call(
        self,
        run_id: str | uuid.UUID,
        call_id: str,
        error: dict[str, Any] | str,
        *,
        uncertain: bool = False,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIToolInvocation:
        """Marks a tool invocation failed, or quarantines it if external outcome is uncertain."""
        from weai.persistence.v2.models.runtime import WeAIExecutionLease

        r_uuid = to_uuid(run_id, "run")
        err_dict = {"message": error} if isinstance(error, str) else dict(error or {})

        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

                inv = await db.scalar(
                    select(WeAIToolInvocation)
                    .where(WeAIToolInvocation.run_id == r_uuid, WeAIToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise HTTPException(status_code=404, detail="Tool invocation not found.")

                now = utcnow()
                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1

                if uncertain:
                    inv.status = "unknown"
                    inv.quarantined = True
                    inv.quarantine_reason = str(err_dict.get("message") or "Ambiguous external side-effect outcome")
                    run.status = "paused"
                    run.error_json = {
                        "code": "EXTERNAL_OUTCOME_UNKNOWN",
                        "call_id": call_id,
                        "tool_name": inv.tool_name,
                        **err_dict,
                    }
                    lease = await db.get(WeAIExecutionLease, r_uuid)
                    if lease is not None:
                        lease.expires_at = now
                    ev = WeAIRunEvent(
                        id=uuid.uuid4(),
                        run_id=r_uuid,
                        sequence=seq,
                        event_type="tool.outcome_unknown",
                        payload_json={
                            "call_id": call_id,
                            "tool_name": inv.tool_name,
                            "quarantined": True,
                            "error": err_dict,
                        },
                        created_at=now,
                    )
                else:
                    inv.status = "failed"
                    inv.completed_at = now
                    inv.result_excerpt = json.dumps(err_dict, ensure_ascii=False)
                    ev = WeAIRunEvent(
                        id=uuid.uuid4(),
                        run_id=r_uuid,
                        sequence=seq,
                        event_type="tool.failed",
                        payload_json={
                            "call_id": call_id,
                            "tool_name": inv.tool_name,
                            "error": err_dict,
                        },
                        created_at=now,
                    )

                run.updated_at = now
                db.add(ev)
                await db.commit()
                return inv

    async def reconcile_tool_invocation(
        self,
        run_id: str | uuid.UUID,
        call_id: str,
        *,
        decision: str,
        reconciled_by: str,
        notes: str | None = None,
        result_excerpt: str | None = None,
    ) -> WeAIToolInvocation:
        """Clears quarantine on an unknown tool invocation after operator/system reconciliation."""
        if decision not in ("completed", "succeeded", "failed", "cancelled"):
            raise ValueError(f"Invalid reconciliation decision: {decision}")

        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")

                inv = await db.scalar(
                    select(WeAIToolInvocation)
                    .where(WeAIToolInvocation.run_id == r_uuid, WeAIToolInvocation.call_id == call_id)
                    .with_for_update()
                )
                if inv is None:
                    raise HTTPException(status_code=404, detail="Tool invocation not found.")

                now = utcnow()
                inv.status = "completed" if decision in ("completed", "succeeded") else decision
                inv.quarantined = False
                inv.quarantine_reason = f"Reconciled as {decision} by {reconciled_by}: {notes or ''}".strip()
                if result_excerpt is not None:
                    inv.result_excerpt = result_excerpt
                inv.completed_at = now

                remaining = await db.scalar(
                    select(func.count())
                    .select_from(WeAIToolInvocation)
                    .where(
                        WeAIToolInvocation.run_id == r_uuid,
                        WeAIToolInvocation.id != inv.id,
                        (WeAIToolInvocation.quarantined.is_(True)) | (WeAIToolInvocation.status == "unknown"),
                    )
                )
                if not remaining and run.status == "paused":
                    run.status = "interrupted"
                    run.error_json = None

                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1
                ev = WeAIRunEvent(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    sequence=seq,
                    event_type="tool.reconciled",
                    payload_json={
                        "call_id": call_id,
                        "tool_name": inv.tool_name,
                        "decision": decision,
                        "reconciled_by": reconciled_by,
                        "notes": notes,
                    },
                    created_at=now,
                )
                run.updated_at = now
                db.add(ev)
                await db.commit()
                return inv
