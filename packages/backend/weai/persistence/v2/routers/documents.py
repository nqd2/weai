"""Document read, inspect, and search routes for Agent Runtime Document API V2."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from openpyxl.utils import range_boundaries
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.indexing import IndexLifecycleManager, IndexNotReadyError
from weai.persistence.v2.models import (
    WeAIDocument,
    WeAIDocumentParagraph,
    WeAIDocumentRevision,
    WeAIDocumentSection,
    WeAIPresentationShape,
    WeAIPresentationSlide,
    WeAIWorkbookCell,
    WeAIWorkbookSheet,
)
from weai.persistence.v2.revision import RevisionError, verify_current_document_permission
from weai.persistence.v2.routers.deps import (
    _raise_revision_http_error,
    get_current_principal,
    get_v2_db,
    get_v2_session_factory,
)

log = logging.getLogger(__name__)

router = APIRouter()

CURSOR_SECRET = os.getenv("AGENT_RUNTIME_CURSOR_SECRET", "agent-runtime-v2-cursor-signing-secret-key-32b")
KID = "k1"


class ReadSpreadsheetRangeRequest(BaseModel):
    sheet_id: str | None = None
    sheet_name: str | None = None
    range: str
    cursor: str | None = None
    max_output_chars: int = 5952


class ReadRangeRequest(BaseModel):
    start: int = 0
    end: int = 100
    cursor: str | None = None
    max_output_chars: int = 5952


class SearchDocumentRequest(BaseModel):
    query: str
    limit: int = 20


def sign_cursor(payload: dict[str, Any]) -> str:
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_json).decode("ascii").rstrip("=")
    msg = f"mhv2c1.{KID}.{payload_b64}".encode("utf-8")
    tag = hmac.new(CURSOR_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"mhv2c1.{KID}.{payload_b64}.{tag}"


def verify_cursor(token: str, expected_scope: str, expected_build_id: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != "mhv2c1":
        raise HTTPException(
            status_code=400,
            detail={"code": "CURSOR_INVALID", "message": "Invalid cursor token format"},
        )
    kid, payload_b64, tag = parts[1], parts[2], parts[3]
    msg = f"mhv2c1.{kid}.{payload_b64}".encode("utf-8")
    expected_tag = hmac.new(CURSOR_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(tag, expected_tag):
        raise HTTPException(
            status_code=400,
            detail={"code": "CURSOR_INVALID", "message": "Cursor signature verification failed"},
        )

    pad = "=" * (-len(payload_b64) % 4)
    try:
        payload_bytes = base64.urlsafe_b64decode(payload_b64 + pad)
        payload = json.loads(payload_bytes)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "CURSOR_INVALID", "message": f"Malformed cursor payload: {exc}"},
        ) from exc

    # Check expiration (15-minute TTL)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    if payload.get("exp", 0) < now_ts:
        raise HTTPException(
            status_code=410,
            detail={"code": "CURSOR_EXPIRED", "message": "Cursor token has expired (15-minute TTL)"},
        )

    # Check scope
    if payload.get("scope") != expected_scope:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CURSOR_SCOPE_MISMATCH",
                "message": "Cursor scope does not match requested resource or range",
            },
        )

    # Check build ID (prevent cross-revision / retired build leakage)
    if payload.get("build") != expected_build_id:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CURSOR_BUILD_RETIRED",
                "message": "Cursor references a retired or superseded index build",
            },
        )

    return payload


@router.get("/documents/{document_id}/inspect")
@router.get("/v2/documents/{document_id}/inspect")
async def inspect_document_endpoint(
    document_id: str,
    revision: int | None = None,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Inspects document metadata, active revision, structure, and coverage proof."""
    request_id = str(uuid.uuid4())
    try:
        doc_uuid = uuid.UUID(document_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid document_id UUID")

    doc = await db.get(WeAIDocument, doc_uuid)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        await verify_current_document_permission(db, doc, principal, "read")
    except RevisionError as exc:
        _raise_revision_http_error(exc)

    # Resolve revision
    if revision is not None:
        stmt_rev = select(WeAIDocumentRevision).where(
            WeAIDocumentRevision.document_id == doc_uuid,
            WeAIDocumentRevision.revision_no == revision,
        )
        res_rev = await db.execute(stmt_rev)
        rev = res_rev.scalar_one_or_none()
        if not rev:
            raise HTTPException(status_code=404, detail=f"Revision {revision} not found")
    else:
        if not doc.current_revision_id:
            raise HTTPException(status_code=404, detail="Document has no committed revisions")
        rev = await db.get(WeAIDocumentRevision, doc.current_revision_id)
        if not rev:
            raise HTTPException(status_code=404, detail="Current revision not found")

    # Resolve active index
    factory = get_v2_session_factory()
    idx_mgr = IndexLifecycleManager(factory)
    try:
        active, build = await idx_mgr.get_active_index_for_revision(rev.id)
    except IndexNotReadyError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "INDEX_NOT_READY",
                "message": f"Index build for revision {rev.revision_no} is still processing.",
            },
        )

    # Gather structural metadata depending on format
    structure_data: dict[str, Any] = {
        "name": doc.name,
        "format_type": doc.format_type,
        "revision_no": rev.revision_no,
        "checksum_sha256": rev.checksum_sha256,
        "byte_size": rev.byte_size,
    }

    if doc.format_type == "xlsx":
        stmt_sheets = (
            select(WeAIWorkbookSheet)
            .where(WeAIWorkbookSheet.index_build_id == build.id)
            .order_by(WeAIWorkbookSheet.sheet_order.asc())
        )
        res_sheets = await db.execute(stmt_sheets)
        sheets = res_sheets.scalars().all()
        structure_data["sheets"] = [
            {
                "sheet_id": str(s.id),
                "sheet_name": s.sheet_name,
                "sheet_order": s.sheet_order,
                "visibility": s.visibility,
                "max_row": s.max_row,
                "max_col": s.max_col,
            }
            for s in sheets
        ]

    elif doc.format_type == "docx":
        stmt_sec = (
            select(WeAIDocumentSection)
            .where(WeAIDocumentSection.index_build_id == build.id)
            .order_by(WeAIDocumentSection.section_order.asc())
        )
        res_sec = await db.execute(stmt_sec)
        sections = res_sec.scalars().all()
        structure_data["sections"] = [
            {
                "section_id": str(s.id),
                "section_order": s.section_order,
                "header_text": s.header_text,
                "footer_text": s.footer_text,
            }
            for s in sections
        ]

    elif doc.format_type == "pptx":
        stmt_slides = (
            select(WeAIPresentationSlide)
            .where(WeAIPresentationSlide.index_build_id == build.id)
            .order_by(WeAIPresentationSlide.slide_order.asc())
        )
        res_slides = await db.execute(stmt_slides)
        slides = res_slides.scalars().all()
        structure_data["slides"] = [
            {
                "slide_id": str(s.id),
                "slide_order": s.slide_order,
                "title": s.title,
                "layout_name": s.layout_name,
            }
            for s in slides
        ]

    return {
        "contract_version": "2.0-draft",
        "request_id": request_id,
        "document_id": str(doc.id),
        "revision_id": str(rev.id),
        "index_build_id": str(build.id),
        "status": "complete",
        "data": structure_data,
        "evidence": [
            {
                "evidence_id": f"ev-{build.id}-summary",
                "locator": f"doc:{doc.id}:rev:{rev.revision_no}",
                "revision": rev.revision_no,
            }
        ],
    }


@router.post("/documents/{document_id}/read-spreadsheet-range")
@router.post("/v2/documents/{document_id}/read-spreadsheet-range")
async def read_spreadsheet_range_endpoint(
    document_id: str,
    body: ReadSpreadsheetRangeRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Reads spreadsheet range enforcing wire JSON pagination budget and signed cursors."""
    request_id = str(uuid.uuid4())
    try:
        doc_uuid = uuid.UUID(document_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid document_id UUID")

    doc = await db.get(WeAIDocument, doc_uuid)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        await verify_current_document_permission(db, doc, principal, "read")
    except RevisionError as exc:
        _raise_revision_http_error(exc)
    if doc.format_type != "xlsx":
        raise HTTPException(status_code=422, detail="Document format is not XLSX")
    if not doc.current_revision_id:
        raise HTTPException(status_code=404, detail="Document has no committed revisions")

    rev = await db.get(WeAIDocumentRevision, doc.current_revision_id)
    factory = get_v2_session_factory()
    idx_mgr = IndexLifecycleManager(factory)
    try:
        active, build = await idx_mgr.get_active_index_for_revision(rev.id)
    except IndexNotReadyError:
        raise HTTPException(
            status_code=409,
            detail={"code": "INDEX_NOT_READY", "message": "Active index build not ready"},
        )

    # Resolve Sheet
    sheet = None
    if body.sheet_id:
        try:
            s_uuid = uuid.UUID(body.sheet_id)
            sheet = await db.get(WeAIWorkbookSheet, s_uuid)
            if sheet is not None and sheet.index_build_id != build.id:
                raise HTTPException(status_code=404, detail="Worksheet not found in this document")
        except ValueError:
            pass
    if not sheet and body.sheet_name:
        stmt_s = select(WeAIWorkbookSheet).where(
            WeAIWorkbookSheet.index_build_id == build.id,
            WeAIWorkbookSheet.sheet_name == body.sheet_name,
        )
        res_s = await db.execute(stmt_s)
        sheet = res_s.scalar_one_or_none()

    if not sheet:
        # Default to first sheet
        stmt_first = (
            select(WeAIWorkbookSheet)
            .where(WeAIWorkbookSheet.index_build_id == build.id)
            .order_by(WeAIWorkbookSheet.sheet_order.asc())
            .limit(1)
        )
        res_first = await db.execute(stmt_first)
        sheet = res_first.scalar_one_or_none()

    if not sheet:
        raise HTTPException(status_code=404, detail="No worksheets found for document")

    # Scope definition for cursor security
    scope_str = f"{doc.id}:{sheet.id}:{body.range}"
    scope_sha256 = hashlib.sha256(scope_str.encode("utf-8")).hexdigest()

    offset = 0
    if body.cursor:
        cursor_payload = verify_cursor(
            token=body.cursor,
            expected_scope=scope_sha256,
            expected_build_id=str(build.id),
        )
        offset = cursor_payload.get("offset", 0)

    # Parse range boundaries
    range_str = body.range.strip()
    try:
        min_col, min_row, max_col, max_row = range_boundaries(range_str)
        if min_col is None or min_row is None or max_col is None or max_row is None:
            raise ValueError()
    except Exception:
        raise HTTPException(status_code=422, detail=f"Invalid cell range expression: '{range_str}'")

    # Fetch cells in range
    stmt_cells = (
        select(WeAIWorkbookCell)
        .where(
            WeAIWorkbookCell.sheet_id == sheet.id,
            WeAIWorkbookCell.row_idx >= min_row,
            WeAIWorkbookCell.row_idx <= max_row,
            WeAIWorkbookCell.col_idx >= min_col,
            WeAIWorkbookCell.col_idx <= max_col,
        )
        .order_by(WeAIWorkbookCell.row_idx.asc(), WeAIWorkbookCell.col_idx.asc())
    )
    res_cells = await db.execute(stmt_cells)
    all_cells = res_cells.scalars().all()

    # Slice starting at offset
    remaining_cells = all_cells[offset:]

    # Check output budget limit
    # First: measure minimal envelope size without any cells
    minimal_envelope = {
        "contract_version": "2.0-draft",
        "request_id": request_id,
        "document_id": str(doc.id),
        "revision_id": str(rev.id),
        "index_build_id": str(build.id),
        "status": "complete",
        "data": {
            "sheet_name": sheet.sheet_name,
            "range": body.range,
            "cells": [],
            "total_in_page": 0,
        },
        "evidence": [
            {
                "evidence_id": f"ev-{build.id}-{sheet.sheet_name}-{body.range}",
                "locator": f"sheet:{sheet.sheet_name}!{body.range}",
                "revision": rev.revision_no,
            }
        ],
        "next_cursor": None,
    }
    min_wire_len = len(json.dumps(minimal_envelope, ensure_ascii=False))
    if min_wire_len > body.max_output_chars:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "OUTPUT_BUDGET_TOO_SMALL",
                "message": f"Minimal envelope ({min_wire_len} chars) exceeds output budget limit of {body.max_output_chars} characters",
                "retryable": False,
                "request_id": request_id,
            },
        )

    # Greedily pack cells while keeping serialized wire JSON body within budget
    packed_cells: list[dict[str, Any]] = []
    has_more = False

    # Pre-calculate dummy next_cursor length for size estimation
    dummy_cursor = sign_cursor(
        {
            "doc": str(doc.id),
            "rev": str(rev.id),
            "build": str(build.id),
            "scope": scope_sha256,
            "offset": 999999,
            "exp": int(datetime.now(timezone.utc).timestamp()) + 900,
        }
    )

    for idx, c in enumerate(remaining_cells):
        cell_dict = {
            "coordinate": c.cell_coordinate,
            "row": c.row_idx,
            "col": c.col_idx,
            "data_type": c.data_type,
            "raw_value": c.raw_value,
            "formula": c.formula_expression,
            "cached_value": c.cached_value,
            "cached_state": c.cached_value_state,
            "number_format": c.number_format,
        }
        trial_cells = packed_cells + [cell_dict]
        # Tentative envelope check
        trial_has_more = (idx + 1) < len(remaining_cells)
        minimal_envelope["data"]["cells"] = trial_cells
        minimal_envelope["data"]["total_in_page"] = len(trial_cells)
        minimal_envelope["next_cursor"] = dummy_cursor if trial_has_more else None

        trial_wire = json.dumps(minimal_envelope, ensure_ascii=False)
        if len(trial_wire) <= body.max_output_chars:
            packed_cells.append(cell_dict)
        else:
            has_more = True
            break

    # Determine next cursor
    next_cursor = None
    if has_more or (offset + len(packed_cells)) < len(all_cells):
        next_offset = offset + len(packed_cells)
        exp_ts = int(datetime.now(timezone.utc).timestamp()) + 900
        next_cursor = sign_cursor(
            {
                "doc": str(doc.id),
                "rev": str(rev.id),
                "build": str(build.id),
                "scope": scope_sha256,
                "offset": next_offset,
                "exp": exp_ts,
            }
        )

    minimal_envelope["data"]["cells"] = packed_cells
    minimal_envelope["data"]["total_in_page"] = len(packed_cells)
    minimal_envelope["next_cursor"] = next_cursor

    # Final assertion of wire budget
    final_wire = json.dumps(minimal_envelope, ensure_ascii=False)
    if len(final_wire) > body.max_output_chars:
        # Fallback reduction if cursor formatting difference pushed over
        if packed_cells:
            packed_cells.pop()
            next_offset = offset + len(packed_cells)
            exp_ts = int(datetime.now(timezone.utc).timestamp()) + 900
            minimal_envelope["next_cursor"] = sign_cursor(
                {
                    "doc": str(doc.id),
                    "rev": str(rev.id),
                    "build": str(build.id),
                    "scope": scope_sha256,
                    "offset": next_offset,
                    "exp": exp_ts,
                }
            )
            minimal_envelope["data"]["cells"] = packed_cells
            minimal_envelope["data"]["total_in_page"] = len(packed_cells)

    return minimal_envelope


@router.post("/documents/{document_id}/read-range")
@router.post("/v2/documents/{document_id}/read-range")
async def read_range_endpoint(
    document_id: str,
    body: ReadRangeRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Reads range of paragraphs/sections for text documents."""
    request_id = str(uuid.uuid4())
    try:
        doc_uuid = uuid.UUID(document_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid document_id UUID")

    doc = await db.get(WeAIDocument, doc_uuid)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        await verify_current_document_permission(db, doc, principal, "read")
    except RevisionError as exc:
        _raise_revision_http_error(exc)
    if not doc.current_revision_id:
        raise HTTPException(status_code=404, detail="Document has no committed revisions")

    rev = await db.get(WeAIDocumentRevision, doc.current_revision_id)
    factory = get_v2_session_factory()
    idx_mgr = IndexLifecycleManager(factory)
    try:
        active, build = await idx_mgr.get_active_index_for_revision(rev.id)
    except IndexNotReadyError:
        raise HTTPException(
            status_code=409,
            detail={"code": "INDEX_NOT_READY", "message": "Index build not ready"},
        )

    # Query paragraphs
    stmt_paras = (
        select(WeAIDocumentParagraph)
        .join(WeAIDocumentSection, WeAIDocumentParagraph.section_id == WeAIDocumentSection.id)
        .where(
            WeAIDocumentSection.index_build_id == build.id,
            WeAIDocumentParagraph.paragraph_order >= body.start,
            WeAIDocumentParagraph.paragraph_order <= body.end,
        )
        .order_by(WeAIDocumentParagraph.paragraph_order.asc())
    )
    res = await db.execute(stmt_paras)
    paras = res.scalars().all()

    return {
        "contract_version": "2.0-draft",
        "request_id": request_id,
        "document_id": str(doc.id),
        "revision_id": str(rev.id),
        "index_build_id": str(build.id),
        "status": "complete",
        "data": {
            "start": body.start,
            "end": body.end,
            "paragraphs": [
                {
                    "order": p.paragraph_order,
                    "style_id": p.style_id,
                    "text": p.raw_text,
                    "runs": p.runs_json,
                }
                for p in paras
            ],
        },
        "evidence": [
            {
                "evidence_id": f"ev-{build.id}-para-{body.start}-{body.end}",
                "locator": f"para:{body.start}-{body.end}",
                "revision": rev.revision_no,
            }
        ],
        "next_cursor": None,
    }


@router.post("/documents/{document_id}/search")
@router.post("/v2/documents/{document_id}/search")
async def search_document_endpoint(
    document_id: str,
    body: SearchDocumentRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Searches content across cells, paragraphs, or slide shapes."""
    request_id = str(uuid.uuid4())
    try:
        doc_uuid = uuid.UUID(document_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid document_id UUID")

    doc = await db.get(WeAIDocument, doc_uuid)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        await verify_current_document_permission(db, doc, principal, "read")
    except RevisionError as exc:
        _raise_revision_http_error(exc)
    if not doc.current_revision_id:
        raise HTTPException(status_code=404, detail="Document has no committed revisions")

    rev = await db.get(WeAIDocumentRevision, doc.current_revision_id)
    factory = get_v2_session_factory()
    idx_mgr = IndexLifecycleManager(factory)
    try:
        active, build = await idx_mgr.get_active_index_for_revision(rev.id)
    except IndexNotReadyError:
        raise HTTPException(
            status_code=409,
            detail={"code": "INDEX_NOT_READY", "message": "Index build not ready"},
        )

    matches: list[dict[str, Any]] = []
    term = f"%{body.query}%"

    if doc.format_type == "xlsx":
        stmt = (
            select(WeAIWorkbookCell)
            .where(
                WeAIWorkbookCell.index_build_id == build.id,
                (WeAIWorkbookCell.raw_value.ilike(term))
                | (WeAIWorkbookCell.formula_expression.ilike(term))
                | (WeAIWorkbookCell.cached_value.ilike(term)),
            )
            .limit(body.limit)
        )
        res = await db.execute(stmt)
        for c in res.scalars():
            matches.append(
                {
                    "type": "cell",
                    "coordinate": c.cell_coordinate,
                    "value": c.raw_value or c.cached_value or c.formula_expression,
                }
            )

    elif doc.format_type == "docx":
        stmt = (
            select(WeAIDocumentParagraph)
            .join(WeAIDocumentSection, WeAIDocumentParagraph.section_id == WeAIDocumentSection.id)
            .where(
                WeAIDocumentSection.index_build_id == build.id,
                WeAIDocumentParagraph.raw_text.ilike(term),
            )
            .limit(body.limit)
        )
        res = await db.execute(stmt)
        for p in res.scalars():
            matches.append(
                {
                    "type": "paragraph",
                    "order": p.paragraph_order,
                    "text": p.raw_text,
                }
            )

    elif doc.format_type == "pptx":
        stmt = (
            select(WeAIPresentationShape)
            .join(WeAIPresentationSlide, WeAIPresentationShape.slide_id == WeAIPresentationSlide.id)
            .where(
                WeAIPresentationSlide.index_build_id == build.id,
                WeAIPresentationShape.text_frame.ilike(term),
            )
            .limit(body.limit)
        )
        res = await db.execute(stmt)
        for s in res.scalars():
            matches.append(
                {
                    "type": "shape",
                    "shape_id": str(s.id),
                    "shape_name": s.shape_name,
                    "text": s.text_frame,
                }
            )

    return {
        "contract_version": "2.0-draft",
        "request_id": request_id,
        "document_id": str(doc.id),
        "revision_id": str(rev.id),
        "index_build_id": str(build.id),
        "status": "complete",
        "data": {
            "query": body.query,
            "total_matches": len(matches),
            "matches": matches,
        },
        "evidence": [
            {
                "evidence_id": f"ev-{build.id}-search-{hashlib.sha256(body.query.encode()).hexdigest()[:8]}",
                "locator": f"search:{body.query}",
                "revision": rev.revision_no,
            }
        ],
    }
