"""Edit proposal document tool for Agent Runtime V2."""

from __future__ import annotations

import datetime
import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.core import WeAIStagedObject
from weai.persistence.v2.models.revisions import WeAIEditPreview, WeAIIdempotencyRecord
from weai.persistence.v2.tools.common import (
    ToolError,
    _resolve_document_and_revision,
    make_envelope,
)

ALLOWED_EDIT_OPERATIONS: dict[str, set[str]] = {
    "xlsx": {
        "set_cell_value",
        "set_cell_formula",
        "insert_rows",
        "delete_rows",
        "insert_columns",
        "delete_columns",
        "rename_sheet",
        "update_range",
    },
    "docx": {
        "replace_paragraph_text",
        "insert_paragraph",
        "delete_paragraph",
        "update_header_footer",
        "replace_text",
    },
    "pptx": {
        "replace_shape_text",
        "update_slide_title",
        "update_speaker_notes",
    },
}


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
) -> dict[str, Any]:
    """Proposes a staged document edit preview with 15-minute TTL. NEVER COMMITS."""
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

    # Invariant: PDF is strictly read-only
    if doc.format_type == "pdf":
        raise ToolError(
            "UNSUPPORTED_EDIT_OPERATION",
            "PDF documents are strictly read-only and cannot be edited",
            status_code=422,
        )

    # Invariant: base_revision must match current revision
    if doc.current_revision_no != int(base_revision):
        raise ToolError(
            "REVISION_CONFLICT",
            f"base_revision {base_revision} does not match current committed revision {doc.current_revision_no}",
            status_code=409,
        )

    if not operations or not isinstance(operations, list):
        raise ToolError("INVALID_ARGUMENT", "Operations must be a non-empty list", status_code=400)

    allowed_ops = ALLOWED_EDIT_OPERATIONS.get(doc.format_type, set())
    for op_item in operations:
        if not isinstance(op_item, dict) or not op_item.get("op"):
            raise ToolError("INVALID_ARGUMENT", "Each operation must be an object with an 'op' field", status_code=400)
        if allowed_ops and op_item["op"] not in allowed_ops:
            raise ToolError(
                "UNSUPPORTED_EDIT_OPERATION",
                f"Operation '{op_item['op']}' is not allowed for format '{doc.format_type}'",
                status_code=422,
            )

    # Canonical patch hash computation (D03b profile)
    simulated_artifact_bytes = json.dumps(
        {"base_sha256": rev.checksum_sha256, "operations": operations},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    simulated_artifact_sha256 = hashlib.sha256(simulated_artifact_bytes).hexdigest()

    patch_payload = {
        "artifact_sha256": simulated_artifact_sha256.lower(),
        "base_revision": int(base_revision),
        "base_sha256": rev.checksum_sha256.lower(),
        "document_id": str(doc.id),
        "operations": operations,
    }
    canonical_patch_bytes = json.dumps(
        patch_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    canonical_patch_hash = hashlib.sha256(b"mhv2:patch:v1\n" + canonical_patch_bytes).hexdigest()

    stmt_idem = select(WeAIIdempotencyRecord).where(
        WeAIIdempotencyRecord.principal_id == principal_id,
        WeAIIdempotencyRecord.operation_kind == "propose_document_edit",
        WeAIIdempotencyRecord.idempotency_key == idempotency_key,
    )
    res_idem = await session.execute(stmt_idem)
    existing_idem = res_idem.scalar_one_or_none()
    if existing_idem:
        if existing_idem.request_fingerprint != canonical_patch_hash:
            raise ToolError("CONFLICT", "Idempotency key reused with different edit operations", status_code=409)
        return existing_idem.cached_response_json

    now = datetime.datetime.now(datetime.timezone.utc)
    expires_at = now + datetime.timedelta(seconds=900)

    staged = WeAIStagedObject(
        checksum_sha256=None,
        staged_object_key=f"v2/staged/{doc.id}/{canonical_patch_hash}",
        document_id=doc.id,
        principal_id=principal_id,
        byte_size=len(simulated_artifact_bytes),
        stage_status="STAGED",
        verified_at=now,
        expires_at=expires_at,
    )
    session.add(staged)
    await session.flush()

    diff_summary = f"Proposed {len(operations)} edit operation(s) on revision {base_revision}"

    preview = WeAIEditPreview(
        document_id=doc.id,
        base_revision_id=rev.id,
        base_revision_no=rev.revision_no,
        base_sha256=rev.checksum_sha256,
        artifact_sha256=simulated_artifact_sha256,
        staged_object_id=staged.id,
        canonical_patch_hash=canonical_patch_hash,
        operations_json=operations,
        diff_summary=diff_summary,
        status="ready",
        expires_at=expires_at,
    )
    session.add(preview)
    await session.flush()

    result_env = make_envelope(
        request_id=req_id,
        document_id=str(doc.id),
        revision_id=str(rev.id),
        index_build_id=str(build.id),
        status="ready",
        data={
            "preview_id": str(preview.id),
            "staged_object_id": str(staged.id),
            "base_revision": int(base_revision),
            "patch_hash": canonical_patch_hash,
            "expires_at": expires_at.isoformat(),
            "diff_summary": diff_summary,
            "operations_count": len(operations),
            "status": "ready",
        },
        evidence=[
            {
                "evidence_id": f"ev-preview-{preview.id}",
                "locator": f"preview://{preview.id}",
                "revision": rev.revision_no,
            }
        ],
    )

    idem_rec = WeAIIdempotencyRecord(
        principal_id=principal_id,
        operation_kind="propose_document_edit",
        idempotency_key=idempotency_key,
        request_fingerprint=canonical_patch_hash,
        response_status_code=200,
        cached_response_json=result_env,
        expires_at=expires_at,
    )
    session.add(idem_rec)
    await session.commit()

    return result_env
