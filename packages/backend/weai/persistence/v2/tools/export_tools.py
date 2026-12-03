"""Export document tool for Agent Runtime V2."""

from __future__ import annotations

import datetime
import hashlib
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.revisions import WeAIIdempotencyRecord
from weai.persistence.v2.models.workers import WeAIDocumentTask, WeAIExportJob
from weai.persistence.v2.tools.common import (
    ToolError,
    _resolve_document_and_revision,
    make_envelope,
)


async def export_document(
    document_id: str,
    format: str,
    idempotency_key: str,
    revision: int | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Dispatches a standalone document export task."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    fmt = format.lower().strip()
    if fmt not in ("pdf", "xlsx", "docx", "csv"):
        raise ToolError("UNSUPPORTED_FORMAT", f"Export format '{format}' is not supported", status_code=400)

    fingerprint = hashlib.sha256(f"{doc.id}:{rev.revision_no}:{fmt}".encode("utf-8")).hexdigest()

    stmt_idem = select(WeAIIdempotencyRecord).where(
        WeAIIdempotencyRecord.principal_id == principal_id,
        WeAIIdempotencyRecord.operation_kind == "export_document",
        WeAIIdempotencyRecord.idempotency_key == idempotency_key,
    )
    res_idem = await session.execute(stmt_idem)
    existing_idem = res_idem.scalar_one_or_none()

    if existing_idem:
        if existing_idem.request_fingerprint != fingerprint:
            raise ToolError("CONFLICT", "Idempotency key reused with different export options", status_code=409)
        return existing_idem.cached_response_json

    task = WeAIDocumentTask(
        document_id=doc.id,
        revision_id=rev.id,
        task_type="export",
        status="pending",
        progress_percent=0,
        created_by=principal_id,
    )
    session.add(task)
    await session.flush()

    export_job = WeAIExportJob(
        id=task.id,
        document_id=doc.id,
        revision_id=rev.id,
        target_format=fmt,
        status="pending",
    )
    session.add(export_job)

    result_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status="pending",
        data={
            "task_id": str(task.id),
            "export_job_id": str(export_job.id),
            "format": fmt,
            "status": "pending",
        },
        evidence=[
            {
                "evidence_id": f"ev-export-{task.id}",
                "locator": f"task://export/{task.id}",
                "revision": rev.revision_no,
            }
        ],
    )

    idem_rec = WeAIIdempotencyRecord(
        principal_id=principal_id,
        operation_kind="export_document",
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        response_status_code=200,
        cached_response_json=result_env,
        expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24),
    )
    session.add(idem_rec)
    await session.commit()

    return result_env
