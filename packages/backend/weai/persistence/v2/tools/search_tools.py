"""Search document tool for Agent Runtime V2."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.canonical import (
    WeAIDocumentParagraph,
    WeAIDocumentSection,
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


async def search_document(
    document_id: str,
    query: str,
    revision: int | None = None,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
    cursor: str | None = None,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Searches indexed document units matching query and filters within wire budget."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session, document_id, revision, principal_id, tenant_id
    )
    assert build is not None

    query_clean = query.strip()
    if not query_clean:
        raise ToolError("INVALID_ARGUMENT", "Search query cannot be empty", status_code=400)

    scope_dict = {
        "query": query_clean.lower(),
        "filters": filters or {},
        "limit": int(limit),
    }
    expected_scope_sha256 = compute_scope_digest(
        operation="search_document",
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
                expected_operation="search_document",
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

    search_term = f"%{query_clean}%"
    candidates: list[dict[str, Any]] = []

    if doc.format_type == "xlsx":
        sheet_filter = (filters or {}).get("sheet_name")
        stmt_cells = (
            select(WeAIWorkbookCell, WeAIWorkbookSheet.sheet_name)
            .join(WeAIWorkbookSheet, WeAIWorkbookCell.sheet_id == WeAIWorkbookSheet.id)
            .where(
                WeAIWorkbookSheet.index_build_id == build.id,
                or_(
                    WeAIWorkbookCell.raw_value.ilike(search_term),
                    WeAIWorkbookCell.cached_value.ilike(search_term),
                    WeAIWorkbookCell.formula_expression.ilike(search_term),
                ),
            )
        )
        if sheet_filter:
            stmt_cells = stmt_cells.where(WeAIWorkbookSheet.sheet_name == sheet_filter)
        stmt_cells = stmt_cells.order_by(
            WeAIWorkbookSheet.sheet_order.asc(),
            WeAIWorkbookCell.row_idx.asc(),
            WeAIWorkbookCell.col_idx.asc(),
        ).limit(limit)
        res_cells = await session.execute(stmt_cells)
        for c, sname in res_cells.all():
            candidates.append(
                {
                    "locator": f"{sname}!{c.cell_coordinate}",
                    "unit_type": "cell",
                    "raw_value": c.raw_value or c.cached_value or c.formula_expression or "",
                    "score": 1.0,
                }
            )
    elif doc.format_type == "docx":
        stmt_paras = (
            select(WeAIDocumentParagraph, WeAIDocumentSection.section_order)
            .join(WeAIDocumentSection, WeAIDocumentParagraph.section_id == WeAIDocumentSection.id)
            .where(
                WeAIDocumentSection.index_build_id == build.id,
                WeAIDocumentParagraph.raw_text.ilike(search_term),
            )
            .order_by(WeAIDocumentSection.section_order.asc(), WeAIDocumentParagraph.paragraph_order.asc())
            .limit(limit)
        )
        res_paras = await session.execute(stmt_paras)
        for p, sec_order in res_paras.all():
            candidates.append(
                {
                    "locator": f"section://{sec_order}/paragraph/{p.paragraph_order}",
                    "unit_type": "paragraph",
                    "raw_value": p.raw_text,
                    "score": 1.0,
                }
            )

    if not candidates:
        stmt_chunks = (
            select(WeAIChunk)
            .where(
                WeAIChunk.index_build_id == build.id,
                WeAIChunk.raw_text.ilike(search_term),
            )
            .order_by(WeAIChunk.stable_ordinal.asc())
            .limit(limit)
        )
        res_chunks = await session.execute(stmt_chunks)
        for chk in res_chunks.scalars().all():
            candidates.append(
                {
                    "locator": f"chunk://{chk.stable_ordinal}",
                    "unit_type": "chunk",
                    "raw_value": chk.raw_text,
                    "score": 1.0,
                }
            )

    base_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        data={"query": query_clean, "total_matches": len(candidates)},
        evidence=[
            {
                "evidence_id": f"ev-{build.id}-search-{hashlib.sha256(query_clean.encode()).hexdigest()[:8]}",
                "locator": f"search://{doc.id}?q={query_clean}",
                "revision": rev.revision_no,
            }
        ],
    )

    def _make_cursor(ord_val: int, frag_val: dict[str, Any] | None) -> str:
        return sign_cursor(
            principal_id=principal_id,
            tenant_id=tenant_id,
            operation="search_document",
            document_id=str(doc.id),
            revision=rev.revision_no,
            source_sha256=rev.checksum_sha256,
            build_id=str(build.id),
            scope_sha256=expected_scope_sha256,
            item_ordinal=ord_val,
            fragment=frag_val,
        )

    try:
        page_env, _ = paginate_records(
            base_envelope=base_env,
            items=candidates,
            items_key="matches",
            make_cursor_fn=_make_cursor,
            max_output_chars=max_output_chars,
            start_ordinal=start_ordinal,
            start_fragment=start_fragment,
            sliceable_field="raw_value",
        )
    except OutputBudgetTooSmallError as exc:
        raise ToolError(exc.code, exc.message, status_code=exc.status_code) from exc

    return page_env
