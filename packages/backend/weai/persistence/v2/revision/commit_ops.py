"""Revision Service commit operations."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import (
    ApprovalStatus,
    PreviewStatus,
    PublicationState,
    WeAIDocument,
    WeAIDocumentApproval,
    WeAIDocumentRevision,
    WeAIEditPreview,
    WeAIIdempotencyRecord,
    WeAIStagedObject,
    utcnow,
)
from weai.persistence.v2.outbox import insert_outbox_event
from weai.persistence.v2.revision.approval import (
    ApprovalExpiredError,
    ApprovalInvalidError,
    RevisionConflictError,
    compute_fixed_approval_expiry,
    ensure_utc,
    validate_approval_for_commit,
    verify_current_document_permission,
)
from weai.persistence.v2.revision.preview import (
    compute_canonical_patch_hash,
    compute_request_fingerprint,
)
from weai.persistence.v2.revision.state_machine import (
    RevisionError,
    validate_stage_transition,
    verify_committed_revision_bytes,
    verify_staged_blob_before_commit,
)
from weai.persistence.v2.storage import V2ObjectStore

from .errors import DocumentNotFoundError, IdempotencyConflictError, PreviewNotFoundError
from .queries import IDEMPOTENCY_TTL, RevisionQueries
from .serializers import _coerce_uuid, _serialize_revision


class CommitOperations(RevisionQueries):
    """Publish one approved preview in a single transaction."""

    @classmethod
    async def commit_preview(
        cls,
        session: AsyncSession,
        store: V2ObjectStore,
        *,
        principal_id: str,
        preview_id: uuid.UUID | str,
        base_revision: int,
        patch_hash: str,
        idempotency_key: str,
        base_sha256: str | None = None,
        artifact_sha256: str | None = None,
        raw_approval_payload: dict[str, Any] | None = None,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Atomically approves and commits a preview in a single database transaction.

        Steps:
        1. Recheck current write permission on the target document (even on idempotent replay).
        2. Check `WeAIIdempotencyRecord` for `(principal_id, 'commit_preview', idempotency_key)`:
           - Same request fingerprint -> return cached committed revision (`idempotent_replay: True`).
           - Different request fingerprint -> raise HTTP 409 `IDEMPOTENCY_CONFLICT`.
        3. Verify base revision bytes and staged artifact bytes in `V2ObjectStore`, and recompute
           canonical `patch_hash` over verified bytes.
        4. In ONE database transaction:
           - Recheck live write permission, 15m approval expiry, base_revision, and patch_hash.
           - Consume `WeAIDocumentApproval` (`status='CONSUMED'`, `consumed_at=now`).
           - Transition `WeAIStagedObject` (`VERIFIED` -> `COMMITTED`).
           - Insert `WeAIDocumentRevision` (`revision_no = base_revision + 1`, `commit_status='COMMITTED'`).
           - Update `WeAIDocument.current_revision_id` and `current_revision_no`.
           - Mark `WeAIEditPreview.status = 'committed'`.
           - Insert `WeAIOutbox` event (`document.revision.committed`).
           - Insert `WeAIIdempotencyRecord`.
           - Verify `now < expires_at` immediately before commit completes.
        """
        clean_idem_key = str(idempotency_key or "").strip()
        if not clean_idem_key:
            raise RevisionError(
                "idempotency_key is required for commit_preview.",
                code="INVALID_ARGUMENT",
                status_code=422,
            )

        prev_uuid = _coerce_uuid(preview_id, "preview_id")
        stmt_prev = (
            select(WeAIEditPreview)
            .where(WeAIEditPreview.id == prev_uuid)
            .execution_options(populate_existing=True)
        )
        preview = (await session.execute(stmt_prev)).scalar_one_or_none()

        # Check existing idempotency record for this principal + key first (in case key was used on another preview)
        stmt_idem = select(WeAIIdempotencyRecord).where(
            WeAIIdempotencyRecord.principal_id == principal_id,
            WeAIIdempotencyRecord.operation_kind == "commit_preview",
            WeAIIdempotencyRecord.idempotency_key == clean_idem_key,
        )
        existing_idem = (await session.execute(stmt_idem)).scalar_one_or_none()

        req_fingerprint = compute_request_fingerprint(
            principal_id=principal_id,
            operation="commit_preview",
            request={
                "base_revision": int(base_revision),
                "patch_hash": str(patch_hash or "").lower(),
                "preview_id": str(prev_uuid),
            },
        )

        if existing_idem is not None:
            if existing_idem.request_fingerprint != req_fingerprint:
                raise IdempotencyConflictError(clean_idem_key, "commit_preview")

            # Even on valid idempotent replay, current resource authorization MUST be verified
            cached_doc_id = existing_idem.cached_response_json.get("document_id")
            if cached_doc_id:
                doc_for_replay = await cls._get_document(session, cached_doc_id)
                await verify_current_document_permission(session, doc_for_replay, principal_id, "edit")
            elif preview is not None:
                doc_for_replay = await cls._get_document(session, preview.document_id)
                await verify_current_document_permission(session, doc_for_replay, principal_id, "edit")

            return {
                **existing_idem.cached_response_json,
                "idempotent_replay": True,
            }

        if preview is None:
            raise PreviewNotFoundError(prev_uuid)

        # Lock document row for serialized publication boundary
        stmt_doc = (
            select(WeAIDocument)
            .where(WeAIDocument.id == preview.document_id, WeAIDocument.is_archived.is_(False))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        doc = (await session.execute(stmt_doc)).scalar_one_or_none()
        if doc is None:
            raise DocumentNotFoundError(preview.document_id)

        # 1. Recheck current write permission at commit time
        await verify_current_document_permission(session, doc, principal_id, "edit")

        # 2. Fetch approval record
        stmt_app = (
            select(WeAIDocumentApproval)
            .where(WeAIDocumentApproval.preview_id == preview.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        approval = (await session.execute(stmt_app)).scalar_one_or_none()

        # 3. Validate approval bindings, LLM self-approval rejection, 15m expiry, patch_hash, and base_revision
        try:
            commit_time = validate_approval_for_commit(
                preview=preview,
                approval_record=approval,
                document=doc,
                principal_id=principal_id,
                supplied_base_revision=int(base_revision),
                supplied_patch_hash=str(patch_hash or ""),
                supplied_base_sha256=base_sha256,
                supplied_artifact_sha256=artifact_sha256,
                raw_approval_payload=raw_approval_payload,
                now_fn=now_fn,
            )
        except ApprovalExpiredError:
            await session.commit()
            raise

        # 4. Pre-commit byte verification: verify base revision and staged object in V2ObjectStore
        base_rev = await cls._get_current_revision(session, doc)
        verify_committed_revision_bytes(store, base_rev)

        staged_obj: WeAIStagedObject | None = None
        if preview.staged_object_id is not None:
            staged_obj = await session.get(WeAIStagedObject, preview.staged_object_id)

        staged_bytes = verify_staged_blob_before_commit(
            store,
            staged_obj,
            preview.artifact_sha256,
        )

        # Recompute canonical patch_hash over verified bytes
        ops = preview.operations_json if isinstance(preview.operations_json, list) else []
        recomputed_patch_hash = compute_canonical_patch_hash(
            document_id=str(doc.id),
            base_revision=preview.base_revision_no,
            base_sha256=base_rev.checksum_sha256,
            operations=ops,
            artifact_sha256=hashlib.sha256(staged_bytes).hexdigest(),
        )
        if recomputed_patch_hash.lower() != preview.canonical_patch_hash.lower():
            raise ApprovalInvalidError(
                "Recomputed canonical patch_hash does not match preview patch_hash.",
                details={
                    "expected_patch_hash": preview.canonical_patch_hash,
                    "recomputed_patch_hash": recomputed_patch_hash,
                },
            )

        # 5. Single-transaction atomic publication mutations
        approver_str = str(principal_id)
        if approval is not None:
            if approval.status != ApprovalStatus.PENDING.value:
                raise ApprovalInvalidError(
                    f"Approval record is already in status '{approval.status}'."
                )
            approval.status = ApprovalStatus.CONSUMED.value
            approval.consumed_at = commit_time
            approval.approver_user_id = approver_str
        else:
            approval = WeAIDocumentApproval(
                id=uuid.uuid4(),
                preview_id=preview.id,
                document_id=doc.id,
                base_revision_no=preview.base_revision_no,
                canonical_patch_hash=preview.canonical_patch_hash,
                approver_user_id=approver_str,
                status=ApprovalStatus.CONSUMED.value,
                consumed_at=commit_time,
                expires_at=compute_fixed_approval_expiry(preview.created_at),
                created_at=preview.created_at,
            )
            session.add(approval)

        if staged_obj is not None:
            validate_stage_transition(staged_obj.stage_status, PublicationState.COMMITTED.value)
            staged_obj.stage_status = PublicationState.COMMITTED.value
            object_key = staged_obj.staged_object_key
        else:
            object_key = f"{store.prefix}blobs/{preview.artifact_sha256}"

        new_rev_no = doc.current_revision_no + 1
        new_rev_id = uuid.uuid4()
        new_rev = WeAIDocumentRevision(
            id=new_rev_id,
            document_id=doc.id,
            revision_no=new_rev_no,
            object_key=object_key,
            checksum_sha256=preview.artifact_sha256,
            byte_size=len(staged_bytes),
            source_metadata={
                "preview_id": str(preview.id),
                "approval_id": str(approval.id),
                "base_revision_no": preview.base_revision_no,
                "canonical_patch_hash": preview.canonical_patch_hash,
                "operations_count": len(ops),
            },
            commit_status=PublicationState.COMMITTED.value,
            committed_by=principal_id,
            committed_at=commit_time,
        )
        session.add(new_rev)
        await session.flush()

        doc.current_revision_id = new_rev.id
        doc.current_revision_no = new_rev_no
        doc.updated_at = commit_time
        preview.status = PreviewStatus.APPLIED.value

        outbox_event = insert_outbox_event(
            session=session,
            event_key=f"doc:{doc.id}:rev:{new_rev_no}",
            event_type="document.revision.committed",
            aggregate_type="ar_document",
            aggregate_id=str(doc.id),
            payload={
                "document_id": str(doc.id),
                "revision_id": str(new_rev.id),
                "revision_no": new_rev_no,
                "base_revision_no": preview.base_revision_no,
                "preview_id": str(preview.id),
                "approval_id": str(approval.id),
                "canonical_patch_hash": preview.canonical_patch_hash,
                "checksum_sha256": new_rev.checksum_sha256,
                "committed_by": principal_id,
                "committed_at": commit_time.isoformat(),
            },
        )

        response_payload = {
            **_serialize_revision(new_rev),
            "preview_id": str(preview.id),
            "approval_id": str(approval.id),
            "base_revision_no": preview.base_revision_no,
            "patch_hash": preview.canonical_patch_hash,
            "canonical_patch_hash": preview.canonical_patch_hash,
            "outbox_event_id": str(outbox_event.id),
            "outbox_event_key": outbox_event.event_key,
            "idempotent_replay": False,
        }

        idem_record = WeAIIdempotencyRecord(
            id=uuid.uuid4(),
            principal_id=principal_id,
            operation_kind="commit_preview",
            idempotency_key=clean_idem_key,
            request_fingerprint=req_fingerprint,
            response_status_code=200,
            cached_response_json=response_payload,
            expires_at=commit_time + IDEMPOTENCY_TTL,
            created_at=commit_time,
        )
        session.add(idem_record)

        # Final pre-commit clock check (D04b race invariant)
        final_now = ensure_utc(now_fn())
        fixed_expires_at = compute_fixed_approval_expiry(preview.created_at)
        if final_now >= min(fixed_expires_at, ensure_utc(preview.expires_at)):
            await session.rollback()
            raise ApprovalExpiredError(preview.id, fixed_expires_at)

        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise RevisionConflictError(
                doc.id,
                expected_base=preview.base_revision_no,
                current_revision=doc.current_revision_no,
            ) from exc

        return response_payload
