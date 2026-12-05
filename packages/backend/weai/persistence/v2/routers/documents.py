"""Document read, inspect, and search routes for Agent Runtime Document API V2."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.routers.deps import get_current_principal, get_v2_db
from weai.persistence.v2.tools.common import ToolError
from weai.persistence.v2.tools.pagination import DEFAULT_WIRE_BUDGET_CHARS
from weai.persistence.v2.tools.read_tools import (
    inspect_document,
    read_document_range,
    read_spreadsheet_range,
)
from weai.persistence.v2.tools.search_tools import search_document

router = APIRouter()


class ReadSpreadsheetRangeRequest(BaseModel):
    sheet_id: str | None = None
    sheet_name: str | None = None
    range: str
    cursor: str | None = None
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS


class ReadRangeRequest(BaseModel):
    start: int = 0
    end: int = 100
    cursor: str | None = None
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS


class SearchDocumentRequest(BaseModel):
    query: str
    filters: dict[str, Any] | None = None
    limit: int = 20
    cursor: str | None = None
    max_output_chars: int = DEFAULT_WIRE_BUDGET_CHARS


def _raise_tool_http_error(exc: ToolError) -> None:
    status_code = 422 if exc.code == "OUTPUT_BUDGET_TOO_SMALL" else exc.status_code
    raise HTTPException(status_code=status_code, detail=exc.to_problem()) from exc


@router.get("/documents/{document_id}/inspect")
@router.get("/v2/documents/{document_id}/inspect")
async def inspect_document_endpoint(
    document_id: str,
    revision: int | None = None,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Inspects document metadata, active revision, structure, and coverage proof."""
    try:
        return await inspect_document(
            document_id,
            revision=revision,
            session=db,
            principal_id=principal,
        )
    except ToolError as exc:
        _raise_tool_http_error(exc)


@router.post("/documents/{document_id}/read-spreadsheet-range")
@router.post("/v2/documents/{document_id}/read-spreadsheet-range")
async def read_spreadsheet_range_endpoint(
    document_id: str,
    body: ReadSpreadsheetRangeRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Reads spreadsheet range enforcing wire JSON pagination budget and signed cursors."""
    try:
        return await read_spreadsheet_range(
            document_id,
            range=body.range,
            sheet_id=body.sheet_id,
            sheet_name=body.sheet_name,
            cursor=body.cursor,
            session=db,
            principal_id=principal,
            max_output_chars=body.max_output_chars,
        )
    except ToolError as exc:
        _raise_tool_http_error(exc)


@router.post("/documents/{document_id}/read-range")
@router.post("/v2/documents/{document_id}/read-range")
async def read_range_endpoint(
    document_id: str,
    body: ReadRangeRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Reads range of paragraphs/sections/chunks within wire JSON pagination budget."""
    try:
        return await read_document_range(
            document_id,
            start=body.start,
            end=body.end,
            cursor=body.cursor,
            session=db,
            principal_id=principal,
            max_output_chars=body.max_output_chars,
        )
    except ToolError as exc:
        _raise_tool_http_error(exc)


@router.post("/documents/{document_id}/search")
@router.post("/v2/documents/{document_id}/search")
async def search_document_endpoint(
    document_id: str,
    body: SearchDocumentRequest,
    db: AsyncSession = Depends(get_v2_db),
    principal: str = Depends(get_current_principal),
) -> dict[str, Any]:
    """Searches content across cells, paragraphs, or chunks within wire JSON pagination budget."""
    try:
        return await search_document(
            document_id,
            query=body.query,
            filters=body.filters,
            limit=body.limit,
            cursor=body.cursor,
            session=db,
            principal_id=principal,
            max_output_chars=body.max_output_chars,
        )
    except ToolError as exc:
        _raise_tool_http_error(exc)
