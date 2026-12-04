"""Revision Service preview operations."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import (
    ApprovalStatus,
    PreviewStatus,
    WeAIDocumentApproval,
    WeAIEditPreview,
    WeAIIdempotencyRecord,
    WeAIStagedObject,
    utcnow,
)
from weai.persistence.v2.parsers.pdf import FormatEditUnsupportedError, PdfParser
from weai.persistence.v2.revision.approval import (
    ApprovalExpiredError,
    ApprovalInvalidError,
    RevisionConflictError,
    compute_fixed_approval_expiry,
    ensure_utc,
    verify_current_document_permission,
)
from weai.persistence.v2.revision.preview import (
    apply_operations_in_memory,
    compute_canonical_patch_hash,
    compute_request_fingerprint,
)
from weai.persistence.v2.revision.state_machine import (
    RevisionError,
    stage_and_verify_artifact,
    verify_committed_revision_bytes,
    verify_staged_blob_before_commit,
)
from weai.persistence.v2.storage import V2ObjectStore

from .errors import IdempotencyConflictError, PreviewNotFoundError
from .queries import IDEMPOTENCY_TTL, RevisionQueries
from .serializers import _coerce_uuid, _serialize_preview


class PreviewOperations(RevisionQueries):
    """Create, verify, and reject staged edit previews."""

    @classmethod
    async def create_preview(
        cls,
        session: AsyncSession,
        store: V2ObjectStore,
        *,
        principal_id: str,
        document_id: uuid.UUID | str,
        operations: list[dict[str, Any]],
        base_revision: int | None = None,
        idempotency_key: str | None = None,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Creates an in-memory edit preview, stages & verifies the resulting artifact, and binds a 15m approval."""
        doc = await cls._get_document(session, document_id)

        # 1. Verify current write permission
        await verify_current_document_permission(session, doc, principal_id, "edit")

        # 2. Enforce PDF Read-Only Invariant unconditionally before any other processing
        if doc.format_type.lower().strip() == "pdf":
            try:
                PdfParser.propose_edit(operations=operations)
            except FormatEditUnsupportedError as exc:
                raise RevisionError(
                    exc.message,
                    code="format_edit_unsupported",
                    status_code=422,
                    retryable=False,
                    details={"format": "pdf", "canonical_code": "UNSUPPORTED_EDIT_OPERATION"},
                ) from exc

        target_base_rev = doc.current_revision_no if base_revision is None else int(base_revision)

        # 3. Check idempotency record if idempotency_key is provided
        clean_idem_key = str(idempotency_key).strip() if idempotency_key else None
        req_fingerprint: str | None = None
        if clean_idem_key:
            req_fingerprint = compute_request_fingerprint(
                principal_id=principal_id,
                operation="create_preview",
                request={
                    "base_revision": target_base_rev,
                    "document_id": str(doc.id),
                    "operations": operations,
                },
            )
            stmt_idem = select(WeAIIdempotencyRecord).where(
                WeAIIdempotencyRecord.principal_id == principal_id,
                WeAIIdempotencyRecord.operation_kind == "create_preview",
                WeAIIdempotencyRecord.idempotency_key == clean_idem_key,
            )
            existing_idem = (await session.execute(stmt_idem)).scalar_one_or_none()
            if existing_idem is not None:
                if existing_idem.request_fingerprint != req_fingerprint:
                    raise IdempotencyConflictError(clean_idem_key, "create_preview")
                return {
                    **existing_idem.cached_response_json,
                    "idempotent_replay": True,
                }

        # 4. Verify base_revision matches current committed revision
        if target_base_rev != doc.current_revision_no:
            raise RevisionConflictError(
                doc.id,
                expected_base=target_base_rev,
                current_revision=doc.current_revision_no,
            )

        current_rev = await cls._get_current_revision(session, doc)
        base_bytes = verify_committed_revision_bytes(store, current_rev)

        # 5. Apply operations in memory (enforcing format capability matrix allowlist)
        staged_bytes, diff_summary, structured_diffs = apply_operations_in_memory(
            format_type=doc.format_type,
            base_bytes=base_bytes,
            operations=operations,
        )

        now = ensure_utc(now_fn())
        fixed_expires_at = compute_fixed_approval_expiry(now)

        # 6. Stage and verify immutable checksum-addressed artifact (`STAGED` -> `VERIFIED`)
        staged_obj, scoped_key, artifact_sha256 = await stage_and_verify_artifact(
            session,
            store,
            staged_bytes,
            document_id=doc.id,
            principal_id=principal_id,
            now_fn=lambda: now,
        )

        # 7. Compute canonical patch_hash per D03b
        canonical_patch_hash = compute_canonical_patch_hash(
            document_id=str(doc.id),
            base_revision=current_rev.revision_no,
            base_sha256=current_rev.checksum_sha256,
            operations=operations,
            artifact_sha256=artifact_sha256,
        )

        # 8. Persist WeAIEditPreview and WeAIDocumentApproval bound to 15-minute window
        preview_id = uuid.uuid4()
        preview = WeAIEditPreview(
            id=preview_id,
            document_id=doc.id,
            base_revision_id=current_rev.id,
            base_revision_no=current_rev.revision_no,
            base_sha256=current_rev.checksum_sha256,
            artifact_sha256=artifact_sha256,
            staged_object_id=staged_obj.id,
            canonical_patch_hash=canonical_patch_hash,
            operations_json=operations,
            diff_summary=diff_summary,
            status=PreviewStatus.READY.value,
            expires_at=fixed_expires_at,
            created_at=now,
        )
        session.add(preview)

        approval = WeAIDocumentApproval(
            id=uuid.uuid4(),
            preview_id=preview_id,
            document_id=doc.id,
            base_revision_no=current_rev.revision_no,
            canonical_patch_hash=canonical_patch_hash,
            approver_user_id=str(principal_id),
            status=ApprovalStatus.PENDING.value,
            consumed_at=None,
            expires_at=fixed_expires_at,
            created_at=now,
        )
        session.add(approval)

        response_payload = _serialize_preview(
            preview,
            doc,
            staged_object_key=scoped_key,
            structured_diffs=structured_diffs,
        )

        if clean_idem_key and req_fingerprint:
            idem_record = WeAIIdempotencyRecord(
                id=uuid.uuid4(),
                principal_id=principal_id,
                operation_kind="create_preview",
                idempotency_key=clean_idem_key,
                request_fingerprint=req_fingerprint,
                response_status_code=201,
                cached_response_json=response_payload,
                expires_at=now + IDEMPOTENCY_TTL,
                created_at=now,
            )
            session.add(idem_record)

        await session.commit()
        return response_payload

    @classmethod
    async def get_preview(
        cls,
        session: AsyncSession,
        *,
        principal_id: str,
        preview_id: uuid.UUID | str,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Retrieves an edit preview after verifying current read permission on its document."""
        prev_uuid = _coerce_uuid(preview_id, "preview_id")
        preview = await session.get(WeAIEditPreview, prev_uuid)
        if preview is None:
            raise PreviewNotFoundError(prev_uuid)

        doc = await cls._get_document(session, preview.document_id)
        await verify_current_document_permission(session, doc, principal_id, "read")

        now = ensure_utc(now_fn())
        fixed_expires_at = compute_fixed_approval_expiry(preview.created_at)
        if preview.status == PreviewStatus.READY.value and now >= min(
            fixed_expires_at, ensure_utc(preview.expires_at)
        ):
            preview.status = PreviewStatus.EXPIRED.value
            await session.commit()

        return _serialize_preview(preview, doc)

    @classmethod
    async def retry_preview(
        cls,
        session: AsyncSession,
        store: V2ObjectStore,
        *,
        principal_id: str,
        preview_id: uuid.UUID | str,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Retries/re-verifies an existing preview WITHOUT extending its 15-minute expiration window."""
        prev_uuid = _coerce_uuid(preview_id, "preview_id")
        preview = await session.get(WeAIEditPreview, prev_uuid)
        if preview is None:
            raise PreviewNotFoundError(prev_uuid)

        doc = await cls._get_document(session, preview.document_id)
        await verify_current_document_permission(session, doc, principal_id, "edit")

        now = ensure_utc(now_fn())
        fixed_expires_at = compute_fixed_approval_expiry(preview.created_at)
        current_expires_at = min(fixed_expires_at, ensure_utc(preview.expires_at))

        # Strictly enforce that retries NEVER extend expiration
        preview.expires_at = current_expires_at

        stmt_app = select(WeAIDocumentApproval).where(WeAIDocumentApproval.preview_id == preview.id)
        approval = (await session.execute(stmt_app)).scalar_one_or_none()
        if approval is not None:
            approval.expires_at = min(fixed_expires_at, ensure_utc(approval.expires_at))

        if now >= current_expires_at or preview.status == PreviewStatus.EXPIRED.value:
            preview.status = PreviewStatus.EXPIRED.value
            if approval is not None and approval.status == ApprovalStatus.PENDING.value:
                approval.status = ApprovalStatus.EXPIRED.value
            await session.commit()
            raise ApprovalExpiredError(preview.id, current_expires_at)

        staged_obj = (
            await session.get(WeAIStagedObject, preview.staged_object_id)
            if preview.staged_object_id
            else None
        )
        verify_staged_blob_before_commit(store, staged_obj, preview.artifact_sha256)
        await session.commit()
        return _serialize_preview(
            preview,
            doc,
            staged_object_key=staged_obj.staged_object_key if staged_obj else None,
        )

    @classmethod
    async def reject_preview(
        cls,
        session: AsyncSession,
        *,
        principal_id: str,
        preview_id: uuid.UUID | str,
        reason: str | None = None,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Explicitly rejects a pending preview so it cannot be committed."""
        prev_uuid = _coerce_uuid(preview_id, "preview_id")
        preview = await session.get(WeAIEditPreview, prev_uuid)
        if preview is None:
            raise PreviewNotFoundError(prev_uuid)

        doc = await cls._get_document(session, preview.document_id)
        await verify_current_document_permission(session, doc, principal_id, "edit")

        if preview.status in (PreviewStatus.APPLIED.value, "committed"):
            raise ApprovalInvalidError("Cannot reject a preview that has already been committed.")

        preview.status = "rejected"
        stmt_app = select(WeAIDocumentApproval).where(WeAIDocumentApproval.preview_id == preview.id)
        approval = (await session.execute(stmt_app)).scalar_one_or_none()
        if approval is not None:
            approval.status = ApprovalStatus.REJECTED.value

        await session.commit()
        res = _serialize_preview(preview, doc)
        if reason:
            res["rejection_reason"] = reason
        return res
