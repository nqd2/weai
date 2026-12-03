"""Quarantined invocation reconciliation and resume payload helpers."""

from __future__ import annotations

from typing import Any

from harness.seams.storage import StorageService
from harness.seams.types import RunStatus
from harness.server.schemas import (
    ReconcileInvocationPayload,
    ResumeRunRequest,
    ServerState,
    get_agent_loop,
    get_storage,
)


def collect_reconciliations(body: ResumeRunRequest, owner_id: str) -> list[ReconcileInvocationPayload]:
    """Extract reconciliation items from a ResumeRunRequest body."""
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


def build_resolution_dict(body: ResumeRunRequest, owner_id: str) -> dict[str, Any]:
    """Normalize approval/input resolution fields from ResumeRunRequest."""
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


async def find_quarantined_invocation_keys(storage: StorageService, run_id: str) -> list[str]:
    """Locate outcome_unknown invocation keys for run_id when storage exposes SQLite inspection."""
    if hasattr(storage, '_ensure_conn') and hasattr(storage, '_fetchall'):
        conn = await storage._ensure_conn()
        rows = await storage._fetchall(
            conn,
            "SELECT invocation_key FROM tool_invocations WHERE run_id = ? AND status = 'outcome_unknown'",
            (run_id,),
        )
        return [str(row['invocation_key']) for row in rows]
    return []


async def handle_reconciliations(
    state: ServerState,
    run_id: str,
    owner_id: str,
    reconciliations: list[ReconcileInvocationPayload],
) -> RunStatus:
    """Apply reconciliation entries to StorageService and return refreshed RunStatus."""
    storage = get_storage(state)
    agent_loop = get_agent_loop(state)
    status = await agent_loop.get_status(run_id, owner_id=owner_id)
    if status is None:
        raise KeyError(f'Run {run_id!r} not found')

    for item in reconciliations:
        inv_key = item.invocation_key
        if not inv_key and item.call_id:
            inv_key = f'{run_id}:{item.call_id}'
        if not inv_key:
            quarantined = await find_quarantined_invocation_keys(storage, run_id)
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
