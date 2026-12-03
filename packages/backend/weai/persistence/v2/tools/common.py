"""Shared error types, response envelopes, and permission/revision resolution for V2 document tools."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.auth import WeAIAccessGrant
from weai.persistence.v2.models.core import (
    WeAIActiveIndex,
    WeAIDocument,
    WeAIDocumentRevision,
    WeAIIndexBuild,
    WeAIIngestionJob,
)

CONTRACT_VERSION = "2.0-draft"


class ToolError(Exception):
    """Standardized tool exception mapped to Phase 0 error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        self.retryable = retryable

    def to_problem(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "request_id": request_id or str(uuid.uuid4()),
            "details": self.details,
        }


DocumentToolError = ToolError


def make_envelope(
    *,
    request_id: str,
    document_id: str | None,
    revision_id: str | None,
    index_build_id: str | None,
    status: str = "complete",
    data: dict[str, Any] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    next_cursor: str | None = None,
) -> dict[str, Any]:
    """Generates standard Phase 0 response envelope."""
    return {
        "contract_version": CONTRACT_VERSION,
        "request_id": request_id,
        "document_id": str(document_id) if document_id else None,
        "revision_id": str(revision_id) if revision_id else None,
        "index_build_id": str(index_build_id) if index_build_id else None,
        "status": status,
        "data": data or {},
        "evidence": evidence or [],
        "next_cursor": next_cursor,
    }


async def _check_document_permission(
    session: AsyncSession,
    doc: WeAIDocument,
    principal_id: str | None,
    tenant_id: str = "default",
    *,
    require_write: bool = False,
) -> None:
    """Verifies current principal and tenant authorization for the given document."""
    if not principal_id or not str(principal_id).strip():
        raise ToolError("FORBIDDEN", "Authenticated principal is required", status_code=403)

    if tenant_id and doc.tenant_id and doc.tenant_id != tenant_id:
        raise ToolError("FORBIDDEN", "Cross-tenant document access denied", status_code=403)

    if doc.owner_id in (principal_id, "system") or principal_id == "admin":
        return

    try:
        grantee_uuid = uuid.UUID(str(principal_id))
    except ValueError:
        grantee_uuid = uuid.uuid5(uuid.NAMESPACE_DNS, f"agent-runtime.v2.principal:{principal_id}")

    stmt_grant = select(WeAIAccessGrant).where(
        WeAIAccessGrant.resource_type.in_(("document", "DOCUMENT")),
        WeAIAccessGrant.resource_id == doc.id,
        WeAIAccessGrant.grantee_id == grantee_uuid,
    )
    res_grant = await session.execute(stmt_grant)
    grants = res_grant.scalars().all()

    valid_permissions = (
        {"write", "edit", "owner", "admin"}
        if require_write
        else {"read", "view", "write", "edit", "owner", "admin"}
    )
    for grant in grants:
        perm_val = getattr(grant, "permission", None) or getattr(grant, "permission_kind", "")
        if str(perm_val).lower() in valid_permissions:
            return

    raise ToolError(
        "FORBIDDEN",
        f"Principal '{principal_id}' does not have permission for document {doc.id}",
        status_code=403,
    )


async def _find_existing_index_job_details(
    session: AsyncSession,
    doc_id: uuid.UUID,
    rev_id: uuid.UUID,
) -> tuple[str, dict[str, Any]]:
    """Finds any existing ingestion job or index build without creating or retrying a job."""
    stmt_job = (
        select(WeAIIngestionJob)
        .where(
            WeAIIngestionJob.document_id == doc_id,
            or_(WeAIIngestionJob.revision_id == rev_id, WeAIIngestionJob.revision_id.is_(None)),
        )
        .order_by(WeAIIngestionJob.created_at.desc())
        .limit(1)
    )
    res_job = await session.execute(stmt_job)
    job = res_job.scalar_one_or_none()

    stmt_build = (
        select(WeAIIndexBuild)
        .where(
            WeAIIndexBuild.document_id == doc_id,
            WeAIIndexBuild.revision_id == rev_id,
        )
        .order_by(WeAIIndexBuild.created_at.desc())
        .limit(1)
    )
    res_build = await session.execute(stmt_build)
    build = res_build.scalar_one_or_none()

    is_failed = (
        (build is not None and build.build_state.upper() == "FAILED")
        or (job is not None and job.index_state.upper() == "FAILED")
    )
    code = "INDEX_FAILED" if is_failed else "INDEX_NOT_READY"
    details = {
        "job_id": str(job.id) if job is not None else (str(build.id) if build is not None else None),
        "build_id": str(build.id) if build is not None else None,
        "index_state": (
            build.build_state if build is not None else (job.index_state if job is not None else "PENDING")
        ),
        "status": "failed" if is_failed else "pending",
    }
    return code, details


async def _resolve_document_and_revision(
    session: AsyncSession,
    document_id: str,
    revision: int | None = None,
    principal_id: str | None = None,
    tenant_id: str = "default",
    *,
    require_write: bool = False,
    require_ready_index: bool = True,
) -> tuple[WeAIDocument, WeAIDocumentRevision, WeAIIndexBuild | None]:
    """Resolves and authorizes document, requested revision, and verified index build.

    Never creates or retries an index build or ingestion job on read/search/inspect.
    """
    try:
        doc_uuid = uuid.UUID(str(document_id))
    except Exception as exc:
        raise ToolError("INVALID_ARGUMENT", f"Invalid document_id UUID: {document_id}", status_code=400) from exc

    doc = await session.get(WeAIDocument, doc_uuid)
    if not doc or doc.is_archived:
        raise ToolError("DOCUMENT_NOT_FOUND", f"Document {document_id} was not found", status_code=404)

    await _check_document_permission(
        session,
        doc,
        principal_id,
        tenant_id=tenant_id,
        require_write=require_write,
    )

    if revision is not None:
        stmt_rev = select(WeAIDocumentRevision).where(
            WeAIDocumentRevision.document_id == doc.id,
            WeAIDocumentRevision.revision_no == int(revision),
        )
        res_rev = await session.execute(stmt_rev)
        rev = res_rev.scalar_one_or_none()
        if not rev:
            raise ToolError(
                "DOCUMENT_NOT_FOUND",
                f"Revision {revision} not found for document {document_id}",
                status_code=404,
            )
    else:
        if not doc.current_revision_id:
            raise ToolError("DOCUMENT_NOT_FOUND", "Document has no committed revisions", status_code=404)
        rev = await session.get(WeAIDocumentRevision, doc.current_revision_id)
        if not rev:
            raise ToolError("DOCUMENT_NOT_FOUND", "Current document revision not found", status_code=404)

    # Resolve active index build for this exact revision
    stmt_active = select(WeAIActiveIndex).where(
        WeAIActiveIndex.document_id == doc.id,
        WeAIActiveIndex.revision_id == rev.id,
    )
    res_active = await session.execute(stmt_active)
    active = res_active.scalar_one_or_none()

    if not active or not active.active_build_id:
        if not require_ready_index:
            return doc, rev, None
        code, details = await _find_existing_index_job_details(session, doc.id, rev.id)
        raise ToolError(
            code,
            "Index build failed" if code == "INDEX_FAILED" else "Index build is still processing or not ready",
            status_code=409,
            details=details,
            retryable=(code == "INDEX_NOT_READY"),
        )

    build = await session.get(WeAIIndexBuild, active.active_build_id)
    if not build or build.build_state != "READY":
        if not require_ready_index:
            return doc, rev, build
        code, details = await _find_existing_index_job_details(session, doc.id, rev.id)
        raise ToolError(
            code,
            "Index build failed" if code == "INDEX_FAILED" else "Index build is not ready",
            status_code=409,
            details=details,
            retryable=(code == "INDEX_NOT_READY"),
        )

    return doc, rev, build
