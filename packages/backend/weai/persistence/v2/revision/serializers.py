"""Identifier parsing and revision response serialization."""

from __future__ import annotations

import uuid
from typing import Any

from weai.persistence.v2.models import WeAIDocument, WeAIDocumentRevision, WeAIEditPreview
from weai.persistence.v2.revision.approval import ensure_utc
from weai.persistence.v2.revision.state_machine import RevisionError


def _coerce_uuid(val: uuid.UUID | str, field_name: str = "id") -> uuid.UUID:
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val).strip())
    except ValueError as exc:
        raise RevisionError(
            f"Invalid UUID for {field_name}: '{val}'.",
            code="INVALID_ARGUMENT",
            status_code=422,
        ) from exc


def _serialize_preview(
    preview: WeAIEditPreview,
    document: WeAIDocument,
    *,
    staged_object_key: str | None = None,
    structured_diffs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    created_iso = ensure_utc(preview.created_at).isoformat()
    expires_iso = ensure_utc(preview.expires_at).isoformat()
    ops = preview.operations_json if isinstance(preview.operations_json, list) else []
    return {
        "preview_id": str(preview.id),
        "id": str(preview.id),
        "document_id": str(preview.document_id),
        "document_name": document.name,
        "format_type": document.format_type,
        "base_revision_id": str(preview.base_revision_id),
        "base_revision": preview.base_revision_no,
        "base_revision_no": preview.base_revision_no,
        "base_sha256": preview.base_sha256,
        "artifact_sha256": preview.artifact_sha256,
        "staged_object_id": str(preview.staged_object_id) if preview.staged_object_id else None,
        "staged_object_key": staged_object_key or f"v2/blobs/{preview.artifact_sha256}",
        "patch_hash": preview.canonical_patch_hash,
        "canonical_patch_hash": preview.canonical_patch_hash,
        "operations": ops,
        "diff_summary": preview.diff_summary,
        "structured_diffs": structured_diffs or [],
        "status": preview.status,
        "created_at": created_iso,
        "expires_at": expires_iso,
    }


def _serialize_revision(rev: WeAIDocumentRevision) -> dict[str, Any]:
    return {
        "revision_id": str(rev.id),
        "id": str(rev.id),
        "document_id": str(rev.document_id),
        "revision_no": rev.revision_no,
        "revision": rev.revision_no,
        "object_key": rev.object_key,
        "checksum_sha256": rev.checksum_sha256,
        "byte_size": rev.byte_size,
        "source_metadata": rev.source_metadata or {},
        "commit_status": rev.commit_status,
        "committed_by": rev.committed_by,
        "committed_at": ensure_utc(rev.committed_at).isoformat() if rev.committed_at else None,
    }
