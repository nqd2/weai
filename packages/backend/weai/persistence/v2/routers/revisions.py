"""Revision Service routes (previews, approval, commit, rollback, history) for Agent Runtime Document API V2."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import WeAIEditPreview, WeAIStagedObject
from weai.persistence.v2.revision.approval import verify_current_document_permission
from weai.persistence.v2.revision.service import RevisionService
from weai.persistence.v2.revision.state_machine import RevisionError, verify_staged_blob_before_commit
from weai.persistence.v2.routers.deps import (
    _get_now_fn,
    _raise_revision_http_error,
    get_current_principal,
    get_v2_db,
    get_v2_store,
)
from weai.persistence.v2.storage import V2ObjectStore

router = APIRouter()


class CreatePreviewRequest(BaseModel):
    base_revision: int | None = None
    operations: list[dict[str, Any]] = Field(default_factory=list)
    idempotency_key: str | None = None


class CommitPreviewRequest(BaseModel):
    model_config = {"extra": "allow"}

    base_revision: int
    patch_hash: str
    idempotency_key: str
    base_sha256: str | None = None
    artifact_sha256: str | None = None


class RejectPreviewRequest(BaseModel):
    reason: str | None = None


class RollbackDocumentRequest(BaseModel):
    target_revision: int
    expected_current_revision: int | None = None
    reason: str = Field(default="Compensating rollback to historical revision", min_length=1)
    idempotency_key: str | None = None


@router.post("/documents/{document_id}/previews", status_code=201)
@router.post("/v2/documents/{document_id}/previews", status_code=201)
@router.post("/documents/{document_id}/propose-edit", status_code=201)
@router.post("/v2/documents/{document_id}/propose-edit", status_code=201)
async def create_preview_endpoint(
    document_id: str,
    body: CreatePreviewRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Creates an in-memory edit preview, stages & verifies the blob, and binds a 15-minute approval window."""
    effective_idem_key = body.idempotency_key or idempotency_key
    try:
        res = await RevisionService.create_preview(
            session=db,
            store=store,
            principal_id=principal,
            document_id=document_id,
            operations=body.operations,
            base_revision=body.base_revision,
            idempotency_key=effective_idem_key,
            now_fn=_get_now_fn(request),
        )
        if res.get("idempotent_replay"):
            response.status_code = 200
        return res
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.get("/documents/{document_id}/previews")
@router.get("/v2/documents/{document_id}/previews")
async def list_document_previews_endpoint(
    document_id: str,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Lists edit previews for a document after verifying read permission."""
    try:
        doc = await RevisionService._get_document(db, document_id)
        await verify_current_document_permission(db, doc, principal, "read")
        stmt = (
            select(WeAIEditPreview)
            .where(WeAIEditPreview.document_id == doc.id)
            .order_by(WeAIEditPreview.created_at.desc())
        )
        previews = list((await db.execute(stmt)).scalars().all())
        return {
            "document_id": str(doc.id),
            "previews": [
                {
                    "preview_id": str(p.id),
                    "document_id": str(p.document_id),
                    "base_revision": p.base_revision_no,
                    "patch_hash": p.canonical_patch_hash,
                    "diff_summary": p.diff_summary,
                    "status": p.status,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                    "expires_at": p.expires_at.isoformat() if p.expires_at else None,
                }
                for p in previews
            ],
        }
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.get("/previews/{preview_id}")
@router.get("/v2/previews/{preview_id}")
async def get_preview_endpoint(
    preview_id: str,
    request: Request,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Retrieves an edit preview and its 15-minute approval metadata."""
    try:
        return await RevisionService.get_preview(
            session=db,
            principal_id=principal,
            preview_id=preview_id,
            now_fn=_get_now_fn(request),
        )
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.get("/previews/{preview_id}/content")
@router.get("/v2/previews/{preview_id}/content")
async def get_preview_content_endpoint(
    preview_id: str,
    request: Request,
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> Response:
    """Streams the verified staged artifact bytes for a preview."""
    try:
        prev_info = await RevisionService.get_preview(
            session=db,
            principal_id=principal,
            preview_id=preview_id,
            now_fn=_get_now_fn(request),
        )
        doc = await RevisionService._get_document(db, prev_info["document_id"])
        staged_obj = (
            await db.get(WeAIStagedObject, uuid.UUID(prev_info["staged_object_id"]))
            if prev_info.get("staged_object_id")
            else None
        )
        raw_bytes = verify_staged_blob_before_commit(
            store,
            staged_obj,
            prev_info["artifact_sha256"],
        )
        return Response(content=raw_bytes, media_type=doc.mime_type)
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.post("/previews/{preview_id}/retry")
@router.post("/v2/previews/{preview_id}/retry")
async def retry_preview_endpoint(
    preview_id: str,
    request: Request,
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Retries/re-verifies a preview WITHOUT extending its 15-minute expiration window."""
    try:
        return await RevisionService.retry_preview(
            session=db,
            store=store,
            principal_id=principal,
            preview_id=preview_id,
            now_fn=_get_now_fn(request),
        )
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.post("/previews/{preview_id}/reject")
@router.post("/v2/previews/{preview_id}/reject")
async def reject_preview_endpoint(
    preview_id: str,
    request: Request,
    body: RejectPreviewRequest | None = None,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Explicitly rejects a pending preview."""
    try:
        return await RevisionService.reject_preview(
            session=db,
            principal_id=principal,
            preview_id=preview_id,
            reason=body.reason if body else None,
            now_fn=_get_now_fn(request),
        )
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.post("/previews/{preview_id}/commit")
@router.post("/v2/previews/{preview_id}/commit")
async def commit_preview_endpoint(
    preview_id: str,
    body: CommitPreviewRequest,
    request: Request,
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Atomically approves and commits a preview in one database transaction."""
    raw_payload = body.model_dump()
    try:
        return await RevisionService.commit_preview(
            session=db,
            store=store,
            principal_id=principal,
            preview_id=preview_id,
            base_revision=body.base_revision,
            patch_hash=body.patch_hash,
            idempotency_key=body.idempotency_key,
            base_sha256=body.base_sha256,
            artifact_sha256=body.artifact_sha256,
            raw_approval_payload=raw_payload,
            now_fn=_get_now_fn(request),
        )
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.post("/documents/{document_id}/rollback")
@router.post("/v2/documents/{document_id}/rollback")
async def rollback_document_endpoint(
    document_id: str,
    body: RollbackDocumentRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Creates a compensating revision pointing to a verified historical revision's bytes."""
    effective_idem_key = body.idempotency_key or idempotency_key
    try:
        return await RevisionService.rollback_document(
            session=db,
            store=store,
            principal_id=principal,
            document_id=document_id,
            target_revision=body.target_revision,
            expected_current_revision=body.expected_current_revision,
            reason=body.reason,
            idempotency_key=effective_idem_key,
            now_fn=_get_now_fn(request),
        )
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.get("/documents/{document_id}/revisions")
@router.get("/v2/documents/{document_id}/revisions")
async def list_document_revisions_endpoint(
    document_id: str,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Lists committed revisions for a document (never exposing uncommitted staged objects)."""
    try:
        revs = await RevisionService.list_revisions(
            session=db,
            principal_id=principal,
            document_id=document_id,
        )
        return {
            "document_id": document_id,
            "revisions": revs,
        }
    except RevisionError as exc:
        _raise_revision_http_error(exc)


@router.get("/documents/{document_id}/content")
@router.get("/v2/documents/{document_id}/content")
async def get_document_content_endpoint(
    document_id: str,
    revision: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_v2_db),
    store: V2ObjectStore = Depends(get_v2_store),
    principal: str = Depends(get_current_principal),
) -> Response:
    """Streams and verifies committed document bytes (failing closed on corruption)."""
    try:
        content, doc, _ = await RevisionService.read_committed_content(
            session=db,
            store=store,
            principal_id=principal,
            document_id=document_id,
            revision_no=revision,
        )
        return Response(content=content, media_type=doc.mime_type)
    except RevisionError as exc:
        _raise_revision_http_error(exc)
