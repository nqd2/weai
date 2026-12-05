"""Long-running analysis, summary, and task status document tools for Agent Runtime V2."""

from __future__ import annotations

import datetime
import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.core import WeAIDocument
from weai.persistence.v2.models.revisions import WeAIIdempotencyRecord
from weai.persistence.v2.models.workers import (
    WeAIAnalysisJob,
    WeAIDocumentTask,
    WeAIExportJob,
    WeAISummaryTask,
)
from weai.persistence.v2.tools.common import (
    ToolError,
    _check_document_permission,
    _resolve_document_and_revision,
    make_envelope,
)


async def execute_document_analysis(
    document_id: str,
    goal: str,
    analysis_spec: dict[str, Any],
    idempotency_key: str,
    revision: int | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Creates an idempotent long-running document analysis task."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    if not goal or not str(goal).strip():
        raise ToolError("INVALID_ARGUMENT", "Analysis goal is required", status_code=400)
    if not isinstance(analysis_spec, dict):
        raise ToolError("INVALID_ARGUMENT", "analysis_spec must be an object", status_code=400)

    fingerprint = hashlib.sha256(
        json.dumps(
            {"doc_id": str(doc.id), "rev": rev.revision_no, "goal": goal, "spec": analysis_spec},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    stmt_idem = select(WeAIIdempotencyRecord).where(
        WeAIIdempotencyRecord.principal_id == principal_id,
        WeAIIdempotencyRecord.operation_kind == "execute_document_analysis",
        WeAIIdempotencyRecord.idempotency_key == idempotency_key,
    )
    res_idem = await session.execute(stmt_idem)
    existing_idem = res_idem.scalar_one_or_none()

    if existing_idem:
        if existing_idem.request_fingerprint != fingerprint:
            raise ToolError("CONFLICT", "Idempotency key reused with different parameters", status_code=409)
        return existing_idem.cached_response_json

    task = WeAIDocumentTask(
        document_id=doc.id,
        revision_id=rev.id,
        task_type="analysis",
        status="pending",
        progress_percent=0,
        created_by=principal_id,
    )
    session.add(task)
    await session.flush()

    job = WeAIAnalysisJob(
        task_id=task.id,
        document_id=doc.id,
        goal=goal,
        specification_json=analysis_spec,
        status="pending",
    )
    session.add(job)

    result_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status="pending",
        data={
            "task_id": str(task.id),
            "job_id": str(job.id),
            "goal": goal,
            "input_scope": analysis_spec.get("scope", "full"),
            "status": "pending",
        },
        evidence=[
            {
                "evidence_id": f"ev-analysis-{task.id}",
                "locator": f"task://analysis/{task.id}",
                "revision": rev.revision_no,
            }
        ],
    )

    idem_rec = WeAIIdempotencyRecord(
        principal_id=principal_id,
        operation_kind="execute_document_analysis",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        response_status_code=200,
        cached_response_json=result_env,
        expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24),
    )
    session.add(idem_rec)
    await session.commit()

    return result_env


async def start_document_summary(
    document_id: str,
    summary_spec: dict[str, Any],
    idempotency_key: str,
    revision: int | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Dispatches an asynchronous summary task."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    if not isinstance(summary_spec, dict):
        raise ToolError("INVALID_ARGUMENT", "summary_spec must be an object", status_code=400)

    fingerprint = hashlib.sha256(
        json.dumps(
            {"doc_id": str(doc.id), "rev": rev.revision_no, "spec": summary_spec},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    stmt_idem = select(WeAIIdempotencyRecord).where(
        WeAIIdempotencyRecord.principal_id == principal_id,
        WeAIIdempotencyRecord.operation_kind == "start_document_summary",
        WeAIIdempotencyRecord.idempotency_key == idempotency_key,
    )
    res_idem = await session.execute(stmt_idem)
    existing_idem = res_idem.scalar_one_or_none()

    if existing_idem:
        if existing_idem.request_fingerprint != fingerprint:
            raise ToolError("CONFLICT", "Idempotency key reused with different summary spec", status_code=409)
        return existing_idem.cached_response_json

    task = WeAIDocumentTask(
        document_id=doc.id,
        revision_id=rev.id,
        task_type="summary",
        status="pending",
        progress_percent=0,
        created_by=principal_id,
    )
    session.add(task)
    await session.flush()

    summary_task = WeAISummaryTask(
        task_id=task.id,
        document_id=doc.id,
        scope_json=summary_spec,
        status="pending",
    )
    session.add(summary_task)

    result_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status="pending",
        data={
            "task_id": str(task.id),
            "summary_task_id": str(summary_task.id),
            "input_scope": summary_spec.get("scope", "full"),
            "status": "pending",
        },
        evidence=[
            {
                "evidence_id": f"ev-summary-{task.id}",
                "locator": f"task://summary/{task.id}",
                "revision": rev.revision_no,
            }
        ],
    )

    idem_rec = WeAIIdempotencyRecord(
        principal_id=principal_id,
        operation_kind="start_document_summary",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        response_status_code=200,
        cached_response_json=result_env,
        expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24),
    )
    session.add(idem_rec)
    await session.commit()

    return result_env


async def get_document_task(
    task_id: str,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Retrieves current execution status, progress, and result of a document task."""
    req_id = request_id or str(uuid.uuid4())
    try:
        task_uuid = uuid.UUID(str(task_id))
    except Exception as exc:
        raise ToolError("INVALID_ARGUMENT", f"Invalid task_id: {task_id}", status_code=400) from exc

    task = await session.get(WeAIDocumentTask, task_uuid)
    if not task:
        raise ToolError("TASK_NOT_FOUND", f"Document task {task_id} not found", status_code=404)

    doc = await session.get(WeAIDocument, task.document_id)
    if not doc or doc.is_archived:
        raise ToolError("DOCUMENT_NOT_FOUND", "Associated document not found", status_code=404)

    await _check_document_permission(session, doc, principal_id, tenant_id=tenant_id)

    job_details: dict[str, Any] = {}
    if task.task_type == "analysis":
        stmt_job = select(WeAIAnalysisJob).where(WeAIAnalysisJob.task_id == task.id)
        res_job = await session.execute(stmt_job)
        job = res_job.scalar_one_or_none()
        if job:
            job_details = {
                "goal": job.goal,
                "verified_outcome": job.verified_outcome_json,
                "evidence_proof": job.evidence_proof_json,
            }
    elif task.task_type == "summary":
        stmt_sum = select(WeAISummaryTask).where(WeAISummaryTask.task_id == task.id)
        res_sum = await session.execute(stmt_sum)
        st = res_sum.scalar_one_or_none()
        if st:
            job_details = {
                "structured_summary": st.structured_summary,
                "citation_anchors": st.citation_anchors_json,
            }
    elif task.task_type == "export":
        exp = await session.get(WeAIExportJob, task.id)
        if exp is None:
            stmt_exp = (
                select(WeAIExportJob)
                .where(
                    WeAIExportJob.document_id == task.document_id,
                    WeAIExportJob.revision_id == task.revision_id,
                )
                .order_by(WeAIExportJob.created_at.desc())
                .limit(1)
            )
            res_exp = await session.execute(stmt_exp)
            exp = res_exp.scalar_one_or_none()
        if exp:
            job_details = {
                "target_format": exp.target_format,
                "exported_object_key": exp.exported_object_key,
                "checksum_sha256": exp.checksum_sha256,
                "byte_size": exp.byte_size,
            }

    return make_envelope(
        request_id=req_id,
        document_id=str(task.document_id),
        revision_id=str(task.revision_id) if task.revision_id else None,
        index_build_id=None,
        status=task.status,
        data={
            "task_id": str(task.id),
            "task_type": task.task_type,
            "status": task.status,
            "progress_percent": task.progress_percent,
            "error_message": task.error_message,
            "details": job_details,
        },
    )
