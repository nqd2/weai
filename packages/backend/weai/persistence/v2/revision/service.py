"""Authoritative document revision service."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import WeAIDocument, WeAIDocumentRevision
from weai.persistence.v2.revision.approval import verify_current_document_permission
from weai.persistence.v2.revision.state_machine import (
    RevisionError,
    get_committed_revisions,
    verify_committed_revision_bytes,
)
from weai.persistence.v2.storage import V2ObjectStore

from .commit_ops import CommitOperations
from .preview_ops import PreviewOperations
from .rollback_ops import RollbackOperations
from .serializers import _serialize_revision


class RevisionService(PreviewOperations, CommitOperations, RollbackOperations):
    """Authoritative V2 Revision Service for preview, approval, atomic commit, and rollback."""

    @classmethod
    async def list_revisions(
        cls,
        session: AsyncSession,
        *,
        principal_id: str,
        document_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        """Lists committed/available revisions for a document after verifying read permission."""
        doc = await cls._get_document(session, document_id)
        await verify_current_document_permission(session, doc, principal_id, "read")
        revisions = await get_committed_revisions(session, doc.id)
        return [_serialize_revision(r) for r in revisions]

    @classmethod
    async def read_committed_content(
        cls,
        session: AsyncSession,
        store: V2ObjectStore,
        *,
        principal_id: str,
        document_id: uuid.UUID | str,
        revision_no: int | None = None,
    ) -> tuple[bytes, WeAIDocument, WeAIDocumentRevision]:
        """Reads and verifies committed document bytes (failing closed on corruption/missing blob)."""
        doc = await cls._get_document(session, document_id)
        await verify_current_document_permission(session, doc, principal_id, "read")

        if revision_no is None:
            rev = await cls._get_current_revision(session, doc)
        else:
            stmt = select(WeAIDocumentRevision).where(
                WeAIDocumentRevision.document_id == doc.id,
                WeAIDocumentRevision.revision_no == int(revision_no),
            )
            rev = (await session.execute(stmt)).scalar_one_or_none()
            if rev is None:
                raise RevisionError(
                    f"Revision {revision_no} not found for document '{doc.id}'.",
                    code="NOT_FOUND",
                    status_code=404,
                )

        content = verify_committed_revision_bytes(store, rev)
        return content, doc, rev
