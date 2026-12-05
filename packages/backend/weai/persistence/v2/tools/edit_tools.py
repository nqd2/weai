"""Edit proposal document tool for Agent Runtime V2."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.revision.service import RevisionService
from weai.persistence.v2.revision.state_machine import RevisionError
from weai.persistence.v2.storage import V2ObjectStore
from weai.persistence.v2.tools.common import (
    ToolError,
    _resolve_document_and_revision,
    make_envelope,
)


async def propose_document_edit(
    document_id: str,
    base_revision: int,
    operations: list[dict[str, Any]],
    idempotency_key: str,
    *,
    session: AsyncSession,
    principal_id: str,
    tenant_id: str = "default",
    request_id: str | None = None,
    store: V2ObjectStore | None = None,
) -> dict[str, Any]:
    """Proposes a staged document edit preview via RevisionService with 15-minute TTL. NEVER COMMITS."""
    req_id = request_id or str(uuid.uuid4())
    doc, rev, build = await _resolve_document_and_revision(
        session,
        document_id,
        base_revision,
        principal_id,
        tenant_id,
        require_write=True,
    )
    assert build is not None

    if not operations or not isinstance(operations, list):
        raise ToolError("INVALID_ARGUMENT", "Operations must be a non-empty list", status_code=400)

    active_store = store or V2ObjectStore()
    try:
        preview_res = await RevisionService.create_preview(
            session=session,
            store=active_store,
            principal_id=principal_id,
            document_id=str(doc.id),
            operations=operations,
            base_revision=int(base_revision),
            idempotency_key=idempotency_key,
        )
    except RevisionError as exc:
        mapped_code = exc.code
        if mapped_code == "format_edit_unsupported":
            mapped_code = "UNSUPPORTED_EDIT_OPERATION"
        elif mapped_code == "IDEMPOTENCY_CONFLICT":
            mapped_code = "CONFLICT"
        raise ToolError(
            mapped_code,
            exc.message,
            status_code=exc.status_code,
            details=exc.details,
            retryable=exc.retryable,
        ) from exc

    return make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status=preview_res.get("status", "ready"),
        data={
            "preview_id": preview_res["preview_id"],
            "staged_object_id": preview_res["staged_object_id"],
            "base_revision": preview_res["base_revision"],
            "base_sha256": preview_res["base_sha256"],
            "artifact_sha256": preview_res["artifact_sha256"],
            "patch_hash": preview_res["patch_hash"],
            "expires_at": preview_res["expires_at"],
            "diff_summary": preview_res["diff_summary"],
            "operations_count": len(preview_res.get("operations") or operations),
            "status": preview_res.get("status", "ready"),
        },
        evidence=[
            {
                "evidence_id": f"ev-preview-{preview_res['preview_id']}",
                "locator": f"preview://{preview_res['preview_id']}",
                "revision": rev.revision_no,
            }
        ],
    )
