"""Shared document queries and revision operation settings."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import WeAIDocument, WeAIDocumentRevision
from weai.persistence.v2.revision.state_machine import RevisionError

from .errors import DocumentNotFoundError
from .serializers import _coerce_uuid

IDEMPOTENCY_TTL = timedelta(hours=24)


class RevisionQueries:
    """Read the current document and revision within the caller’s session."""

    @staticmethod
    async def _get_document(session: AsyncSession, document_id: uuid.UUID | str) -> WeAIDocument:
        doc_uuid = _coerce_uuid(document_id, "document_id")
        stmt = (
            select(WeAIDocument)
            .where(WeAIDocument.id == doc_uuid, WeAIDocument.is_archived.is_(False))
            .execution_options(populate_existing=True)
        )
        doc = (await session.execute(stmt)).scalar_one_or_none()
        if doc is None:
            raise DocumentNotFoundError(doc_uuid)
        return doc

    @staticmethod
    async def _get_current_revision(
        session: AsyncSession,
        document: WeAIDocument,
    ) -> WeAIDocumentRevision:
        rev: WeAIDocumentRevision | None = None
        if document.current_revision_id is not None:
            rev = await session.get(WeAIDocumentRevision, document.current_revision_id)
        if rev is None:
            stmt = select(WeAIDocumentRevision).where(
                WeAIDocumentRevision.document_id == document.id,
                WeAIDocumentRevision.revision_no == document.current_revision_no,
            )
            rev = (await session.execute(stmt)).scalar_one_or_none()
        if rev is None:
            raise RevisionError(
                f"Current revision {document.current_revision_no} for document '{document.id}' not found.",
                code="NOT_FOUND",
                status_code=404,
            )
        return rev
