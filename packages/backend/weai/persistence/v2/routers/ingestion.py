"""Document ingestion and status routes for Agent Runtime Document API V2."""

from __future__ import annotations

import base64
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from weai.persistence.v2.ingestion import IngestionError, IngestionPipeline
from weai.persistence.v2.routers.deps import get_current_principal, get_v2_session_factory

router = APIRouter()


class IngestDocumentPayload(BaseModel):
    filename: str
    content_type: str
    idempotency_key: str
    content_b64: str | None = None
    receipt_id: str | None = None
    expected_sha256: str | None = None
    target_folder_id: str | None = None


@router.post("/documents/ingest")
@router.post("/v2/documents/ingest")
async def ingest_document_endpoint(
    request: Request,
    payload: IngestDocumentPayload | None = None,
    file: UploadFile | None = File(None),
    filename: str | None = Form(None),
    idempotency_key: str | None = Form(None),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Ingests file via direct base64 JSON payload, multipart upload, or upload receipt."""
    factory = get_v2_session_factory()
    pipeline = IngestionPipeline(session_factory=factory)

    raw_bytes: bytes | None = None
    target_filename: str = ""
    target_content_type: str = "application/octet-stream"
    target_idempotency_key: str = ""
    receipt_uuid: uuid.UUID | None = None
    expected_sha256: str | None = None
    target_folder_uuid: uuid.UUID | None = None

    if file is not None:
        raw_bytes = await file.read()
        target_filename = filename or file.filename or "uploaded_file"
        target_content_type = file.content_type or "application/octet-stream"
        target_idempotency_key = idempotency_key or str(uuid.uuid4())
    elif payload is not None:
        target_filename = payload.filename
        target_content_type = payload.content_type
        target_idempotency_key = payload.idempotency_key
        expected_sha256 = payload.expected_sha256
        if payload.content_b64:
            raw_bytes = base64.b64decode(payload.content_b64)
        if payload.receipt_id:
            try:
                receipt_uuid = uuid.UUID(payload.receipt_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid receipt_id UUID")
        if payload.target_folder_id:
            try:
                target_folder_uuid = uuid.UUID(payload.target_folder_id)
            except ValueError:
                pass
    else:
        raise HTTPException(status_code=400, detail="No ingestion payload or file provided")

    try:
        res = await pipeline.start_ingestion(
            principal_id=principal,
            filename=target_filename,
            content_type=target_content_type,
            idempotency_key=target_idempotency_key,
            data=raw_bytes,
            receipt_id=receipt_uuid,
            expected_sha256=expected_sha256,
            target_folder_id=target_folder_uuid,
        )
        return res
    except IngestionError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )


@router.get("/documents/{document_id}/ingestion-status/{job_id}")
@router.get("/v2/documents/{document_id}/ingestion-status/{job_id}")
async def ingestion_status_endpoint(
    document_id: str,
    job_id: str,
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Returns the current processing status of an ingestion job."""
    factory = get_v2_session_factory()
    pipeline = IngestionPipeline(session_factory=factory)
    try:
        j_uuid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job_id UUID")

    try:
        return await pipeline.get_ingestion_status(job_id=j_uuid, principal_id=principal)
    except IngestionError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            },
        )
