"""Read and inspect canonical document tools for Agent Runtime V2."""

from __future__ import annotations

import uuid
from typing import Any

from openpyxl.utils import range_boundaries
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.coverage import CoverageType, build_coverage_proof
from weai.persistence.v2.models.canonical import (
    WeAIDocumentParagraph,
    WeAIDocumentSection,
    WeAIPresentationShape,
    WeAIPresentationSlide,
    WeAIWorkbookCell,
    WeAIWorkbookSheet,
)
from weai.persistence.v2.models.core import WeAIChunk
from weai.persistence.v2.tools.common import (
    ToolError,
    _resolve_document_and_revision,
    make_envelope,
)
from weai.persistence.v2.tools.cursor import (
    CursorError,
    compute_scope_digest,
    sign_cursor,
    verify_cursor,
)
from weai.persistence.v2.tools.pagination import (
    DEFAULT_WIRE_BUDGET_CHARS,
    OutputBudgetTooSmallError,
    paginate_records,
)


async def inspect_document(
    document_id: str,
    revision: int | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Inspects structural metadata, sheet/section breakdown, and coverage proofs."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    structure_data: dict[str, Any] = {
        "name": doc.name,
        "format_type": doc.format_type,
        "revision_no": rev.revision_no,
        "checksum_sha256": rev.checksum_sha256,
        "byte_size": rev.byte_size,
        "index_status": build.build_state,
        "coverage_proof": build.coverage_proof,
    }

    evidence: list[dict[str, Any]] = [
        {
            "evidence_id": f"ev-{build.id}-inspect",
            "locator": f"{doc.format_type}://{doc.id}/rev/{rev.revision_no}",
            "revision": rev.revision_no,
        }
    ]

    if doc.format_type == "xlsx":
        stmt_sheets = (
            select(WeAIWorkbookSheet)
            .where(WeAIWorkbookSheet.index_build_id == build.id)
            .order_by(WeAIWorkbookSheet.sheet_order.asc())
        )
        res_sheets = await session.execute(stmt_sheets)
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
        res_sec = await session.execute(stmt_sec)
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
        res_slides = await session.execute(stmt_slides)
        slides = res_slides.scalars().all()
        structure_data["slides"] = [
            {
                "slide_id": str(s.id),
                "slide_order": s.slide_order,
                "slide_number": s.slide_number,
                "title": s.title,
                "layout_name": s.layout_name,
            }
            for s in slides
        ]

    elif doc.format_type == "pdf":
        stmt_chunks = select(func.count(WeAIChunk.id)).where(WeAIChunk.index_build_id == build.id)
        res_chunks = await session.execute(stmt_chunks)
        chunk_count = res_chunks.scalar() or 0
        structure_data["pages"] = {"total_pages": chunk_count, "read_only": True}

    return make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status="complete",
        data=structure_data,
        evidence=evidence,
        next_cursor=None,
    )


async def read_document_range(
    document_id: str,
    revision: int | None = None,
    start: int = 0,
    end: int = 100,
    cursor: str | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Reads sequential document sections/paragraphs within wire budget pagination."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    if int(start) < 0 or int(end) < int(start):
        raise ToolError("INVALID_ARGUMENT", f"Invalid range bounds: start={start}, end={end}", status_code=400)

    scope_dict = {"start": int(start), "end": int(end)}
    expected_scope_sha256 = compute_scope_digest(
        operation="read_document_range",
        document_id=str(doc.id),
        revision=rev.revision_no,
        source_sha256=rev.checksum_sha256,
        build_id=str(build.id),
        scope=scope_dict,
    )

    start_ordinal = 0
    start_fragment: dict[str, Any] | None = None

    if cursor:
        try:
            payload = verify_cursor(
                cursor,
                expected_principal_id=principal_id,
                expected_tenant_id=tenant_id,
                expected_operation="read_document_range",
                expected_document_id=str(doc.id),
                expected_revision=rev.revision_no,
                expected_source_sha256=rev.checksum_sha256,
                expected_build_id=str(build.id),
                expected_scope_sha256=expected_scope_sha256,
            )
            start_ordinal = payload["position"]["item_ordinal"]
            start_fragment = payload["position"]["fragment"]
        except CursorError as exc:
            raise ToolError(exc.code, exc.message, status_code=exc.status_code) from exc

    # Query paragraphs (DOCX), slide shapes (PPTX), or chunks (PDF / fallback)
    unit_type = "chunk"
    if doc.format_type == "docx":
        stmt_docx = (
            select(WeAIDocumentParagraph, WeAIDocumentSection.section_order)
            .join(WeAIDocumentSection, WeAIDocumentParagraph.section_id == WeAIDocumentSection.id)
            .where(
                WeAIDocumentSection.index_build_id == build.id,
                WeAIDocumentParagraph.paragraph_order >= int(start),
                WeAIDocumentParagraph.paragraph_order <= int(end),
            )
            .order_by(WeAIDocumentSection.section_order.asc(), WeAIDocumentParagraph.paragraph_order.asc())
        )
        res_docx = await session.execute(stmt_docx)
        rows = res_docx.all()
        if rows:
            unit_type = "paragraph"
            items = [
                {
                    "section_order": sec_order,
                    "order": p.paragraph_order,
                    "style": p.style_id,
                    "raw_value": p.raw_text,
                }
                for p, sec_order in rows
            ]
        else:
            items = []
    elif doc.format_type == "pptx":
        stmt_pptx = (
            select(WeAIPresentationShape, WeAIPresentationSlide.slide_number)
            .join(WeAIPresentationSlide, WeAIPresentationShape.slide_id == WeAIPresentationSlide.id)
            .where(
                WeAIPresentationSlide.index_build_id == build.id,
                WeAIPresentationSlide.slide_order >= int(start),
                WeAIPresentationSlide.slide_order <= int(end),
            )
            .order_by(WeAIPresentationSlide.slide_order.asc())
        )
        res_pptx = await session.execute(stmt_pptx)
        rows = res_pptx.all()
        if rows:
            unit_type = "shape"
            items = [
                {
                    "slide_number": slide_no,
                    "shape_name": shp.shape_name,
                    "shape_type": shp.shape_type,
                    "raw_value": shp.text_frame or "",
                }
                for shp, slide_no in rows
            ]
        else:
            items = []
    else:
        items = []

    if not items:
        stmt_chunks = (
            select(WeAIChunk)
            .where(
                WeAIChunk.index_build_id == build.id,
                WeAIChunk.stable_ordinal >= int(start),
                WeAIChunk.stable_ordinal <= int(end),
            )
            .order_by(WeAIChunk.stable_ordinal.asc())
        )
        res_chunks = await session.execute(stmt_chunks)
        chunks = res_chunks.scalars().all()
        items = [
            {
                "order": c.stable_ordinal,
                "raw_value": c.raw_text,
            }
            for c in chunks
        ]

    base_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        data={"scope": scope_dict, "total_candidates": len(items)},
        evidence=[
            {
                "evidence_id": f"ev-{build.id}-range-{start}-{end}",
                "locator": f"{doc.format_type}://{doc.id}/range/{start}-{end}",
                "revision": rev.revision_no,
            }
        ],
    )

    def _make_cursor(ord_val: int, frag_val: dict[str, Any] | None) -> str:
        return sign_cursor(
            principal_id=principal_id,
            tenant_id=tenant_id,
            operation="read_document_range",
            document_id=str(doc.id),
            revision=rev.revision_no,
            source_sha256=rev.checksum_sha256,
            build_id=str(build.id),
            scope_sha256=expected_scope_sha256,
            item_ordinal=ord_val,
            fragment=frag_val,
        )

    def _update_envelope(
        env: dict[str, Any],
        whole_intervals: list[list[int]],
        frag_meta: dict[str, Any] | None,
    ) -> None:
        if frag_meta is not None:
            env["data"]["partial_fragment"] = frag_meta
        else:
            env["data"].pop("partial_fragment", None)
        if max_output_chars >= 1200:
            proof = build_coverage_proof(
                coverage_type=CoverageType.RETRIEVAL_COVERAGE,
                document_id=str(doc.id),
                revision=rev.revision_no,
                source_sha256=rev.checksum_sha256,
                index_build_id=str(build.id),
                unit_type=unit_type,
                scope_id=f"range:{start}-{end}",
                enumerated_total=len(items),
                intervals=whole_intervals,
                proof_id=f"proof-{req_id}",
                verified_at="2026-11-14T00:00:00Z",
            )
            env["data"]["retrieval_coverage"] = proof.to_dict()

    try:
        page_env, _ = paginate_records(
            base_envelope=base_env,
            items=items,
            items_key="items",
            make_cursor_fn=_make_cursor,
            update_envelope_fn=_update_envelope,
            max_output_chars=max_output_chars,
            start_ordinal=start_ordinal,
            start_fragment=start_fragment,
            sliceable_field="raw_value",
        )
    except OutputBudgetTooSmallError as exc:
        raise ToolError(exc.code, exc.message, status_code=exc.status_code) from exc

    return page_env


async def read_spreadsheet_range(
    document_id: str,
    range: str,
    revision: int | None = None,
    sheet_id: str | None = None,
    sheet_name: str | None = None,
    cursor: str | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Reads a bounded A1 cell range from an XLSX worksheet within wire budget pagination."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    if doc.format_type != "xlsx":
        raise ToolError(
            "UNSUPPORTED_FORMAT",
            f"read_spreadsheet_range is only valid for xlsx, got {doc.format_type}",
            status_code=400,
        )

    # Extract embedded sheet name from 'Sheet1!A1:B10' if sheet_name not explicitly passed
    range_clean = range.strip()
    if "!" in range_clean:
        sheet_prefix, range_clean = range_clean.split("!", 1)
        range_clean = range_clean.strip()
        if not sheet_name and not sheet_id:
            sheet_name = sheet_prefix.strip().strip("'")

    # Resolve sheet
    sheet: WeAIWorkbookSheet | None = None
    if sheet_id:
        try:
            sheet_uuid = uuid.UUID(str(sheet_id))
            candidate = await session.get(WeAIWorkbookSheet, sheet_uuid)
            if candidate and candidate.index_build_id == build.id:
                sheet = candidate
        except Exception:
            sheet = None
    elif sheet_name:
        stmt_sheet = select(WeAIWorkbookSheet).where(
            WeAIWorkbookSheet.index_build_id == build.id,
            WeAIWorkbookSheet.sheet_name == sheet_name,
        )
        res_sheet = await session.execute(stmt_sheet)
        sheet = res_sheet.scalar_one_or_none()
    else:
        stmt_first = (
            select(WeAIWorkbookSheet)
            .where(WeAIWorkbookSheet.index_build_id == build.id)
            .order_by(WeAIWorkbookSheet.sheet_order.asc())
            .limit(1)
        )
        res_first = await session.execute(stmt_first)
        sheet = res_first.scalar_one_or_none()

    if not sheet:
        raise ToolError("INVALID_ARGUMENT", "Worksheet not found", status_code=404)

    try:
        min_col, min_row, max_col, max_row = range_boundaries(range_clean)
        if min_col is None or min_row is None:
            raise ValueError("Invalid boundaries")
        if max_col is None:
            max_col = min_col
        if max_row is None:
            max_row = min_row
    except Exception as exc:
        raise ToolError("INVALID_ARGUMENT", f"Invalid A1 range syntax: {range}", status_code=400) from exc

    scope_dict = {
        "sheet_id": str(sheet.id),
        "sheet_name": sheet.sheet_name,
        "range": range_clean,
        "min_row": min_row,
        "min_col": min_col,
        "max_row": max_row,
        "max_col": max_col,
    }
    expected_scope_sha256 = compute_scope_digest(
        operation="read_spreadsheet_range",
        document_id=str(doc.id),
        revision=rev.revision_no,
        source_sha256=rev.checksum_sha256,
        build_id=str(build.id),
        scope=scope_dict,
    )

    start_ordinal = 0
    start_fragment: dict[str, Any] | None = None

    if cursor:
        try:
            payload = verify_cursor(
                cursor,
                expected_principal_id=principal_id,
                expected_tenant_id=tenant_id,
                expected_operation="read_spreadsheet_range",
                expected_document_id=str(doc.id),
                expected_revision=rev.revision_no,
                expected_source_sha256=rev.checksum_sha256,
                expected_build_id=str(build.id),
                expected_scope_sha256=expected_scope_sha256,
            )
            start_ordinal = payload["position"]["item_ordinal"]
            start_fragment = payload["position"]["fragment"]
        except CursorError as exc:
            raise ToolError(exc.code, exc.message, status_code=exc.status_code) from exc

    # Query cells ordered row asc, col asc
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
    res_cells = await session.execute(stmt_cells)
    cells = res_cells.scalars().all()

    def _serialize_cell(c: WeAIWorkbookCell) -> dict[str, Any]:
        return {
            "coordinate": c.cell_coordinate,
            "row": c.row_idx,
            "col": c.col_idx,
            "data_type": c.data_type,
            "raw_value": c.raw_value or "",
            "formula": c.formula_expression,
            "cached_value": c.cached_value,
            "cached_state": c.cached_value_state,
            "number_format": c.number_format,
        }

    base_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        data={
            "sheet_id": str(sheet.id),
            "sheet_name": sheet.sheet_name,
            "range": range_clean,
            "total_cells": len(cells),
        },
        evidence=[
            {
                "evidence_id": f"ev-{build.id}-{sheet.sheet_name}-{range_clean}",
                "locator": f"xlsx://{doc.id}/sheets/{sheet.sheet_name}/cells/{range_clean}",
                "revision": rev.revision_no,
            }
        ],
    )

    def _make_cursor(ord_val: int, frag_val: dict[str, Any] | None) -> str:
        return sign_cursor(
            principal_id=principal_id,
            tenant_id=tenant_id,
            operation="read_spreadsheet_range",
            document_id=str(doc.id),
            revision=rev.revision_no,
            source_sha256=rev.checksum_sha256,
            build_id=str(build.id),
            scope_sha256=expected_scope_sha256,
            item_ordinal=ord_val,
            fragment=frag_val,
        )

    def _update_envelope(
        env: dict[str, Any],
        whole_intervals: list[list[int]],
        frag_meta: dict[str, Any] | None,
    ) -> None:
        if frag_meta is not None:
            env["data"]["partial_fragment"] = frag_meta
        else:
            env["data"].pop("partial_fragment", None)
        if max_output_chars >= 1200:
            proof = build_coverage_proof(
                coverage_type=CoverageType.RETRIEVAL_COVERAGE,
                document_id=str(doc.id),
                revision=rev.revision_no,
                source_sha256=rev.checksum_sha256,
                index_build_id=str(build.id),
                unit_type="cell",
                scope_id=f"{sheet.sheet_name}!{range_clean}",
                enumerated_total=len(cells),
                intervals=whole_intervals,
                proof_id=f"proof-{req_id}",
                verified_at="2026-11-14T00:00:00Z",
            )
            env["data"]["retrieval_coverage"] = proof.to_dict()

    try:
        page_env, _ = paginate_records(
            base_envelope=base_env,
            items=cells,
            items_key="cells",
            serialize_item_fn=_serialize_cell,
            make_cursor_fn=_make_cursor,
            update_envelope_fn=_update_envelope,
            max_output_chars=max_output_chars,
            start_ordinal=start_ordinal,
            start_fragment=start_fragment,
            sliceable_field="raw_value",
        )
    except OutputBudgetTooSmallError as exc:
        raise ToolError(exc.code, exc.message, status_code=exc.status_code) from exc

    return page_env
