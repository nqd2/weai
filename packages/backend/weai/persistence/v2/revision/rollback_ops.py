"""Revision Service rollback operations."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models import (
    PublicationState,
    WeAICompensatingRevision,
    WeAIDocument,
    WeAIDocumentRevision,
    WeAIIdempotencyRecord,
    WeAIObjectRegistry,
    utcnow,
)
from weai.persistence.v2.outbox import insert_outbox_event
from weai.persistence.v2.revision.approval import (
    RevisionConflictError,
    ensure_utc,
    verify_current_document_permission,
)
from weai.persistence.v2.revision.preview import compute_request_fingerprint
from weai.persistence.v2.revision.state_machine import RevisionError, verify_committed_revision_bytes
from weai.persistence.v2.storage import V2ObjectStore

from .errors import DocumentNotFoundError, IdempotencyConflictError
from .queries import IDEMPOTENCY_TTL, RevisionQueries
from .serializers import _coerce_uuid, _serialize_revision


class RollbackOperations(RevisionQueries):
    """Publish a compensating revision while retaining document history."""

    @classmethod
    async def rollback_document(
        cls,
        session: AsyncSession,
        store: V2ObjectStore,
        *,
        principal_id: str,
        document_id: uuid.UUID | str,
        target_revision: int,
        expected_current_revision: int | None = None,
        reason: str = "Compensating rollback to historical revision",
        idempotency_key: str | None = None,
        now_fn: Any = utcnow,
    ) -> dict[str, Any]:
        """Creates a new compensating revision (`N + 1`) pointing to historical target's verified bytes.

        Never deletes or overwrites prior revision rows, preserving the complete audit history.
        """
        doc_uuid = _coerce_uuid(document_id, "document_id")
        stmt_doc = (
            select(WeAIDocument)
            .where(WeAIDocument.id == doc_uuid, WeAIDocument.is_archived.is_(False))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        doc = (await session.execute(stmt_doc)).scalar_one_or_none()
        if doc is None:
            raise DocumentNotFoundError(doc_uuid)

        # 1. Verify current write permission
        await verify_current_document_permission(session, doc, principal_id, "edit")

        clean_idem_key = str(idempotency_key).strip() if idempotency_key else None
        req_fingerprint: str | None = None
        if clean_idem_key:
            req_fingerprint = compute_request_fingerprint(
                principal_id=principal_id,
                operation="rollback_document",
                request={
                    "document_id": str(doc.id),
                    "expected_current_revision": expected_current_revision,
                    "reason": str(reason or ""),
                    "target_revision": int(target_revision),
                },
            )
            stmt_idem = select(WeAIIdempotencyRecord).where(
                WeAIIdempotencyRecord.principal_id == principal_id,
                WeAIIdempotencyRecord.operation_kind == "rollback_document",
                WeAIIdempotencyRecord.idempotency_key == clean_idem_key,
            )
            existing_idem = (await session.execute(stmt_idem)).scalar_one_or_none()
            if existing_idem is not None:
                if existing_idem.request_fingerprint != req_fingerprint:
                    raise IdempotencyConflictError(clean_idem_key, "rollback_document")
                return {
                    **existing_idem.cached_response_json,
                    "idempotent_replay": True,
                }

        if expected_current_revision is not None and int(expected_current_revision) != doc.current_revision_no:
            raise RevisionConflictError(
                doc.id,
                expected_base=int(expected_current_revision),
                current_revision=doc.current_revision_no,
            )

        target_rev_no = int(target_revision)
        if target_rev_no < 1 or target_rev_no >= doc.current_revision_no:
            raise RevisionError(
                f"Invalid rollback target_revision {target_rev_no}: must be between 1 and {doc.current_revision_no - 1}.",
                code="REVISION_CONFLICT" if target_rev_no == doc.current_revision_no else "INVALID_ARGUMENT",
                status_code=409 if target_rev_no == doc.current_revision_no else 422,
                details={
                    "target_revision": target_rev_no,
                    "current_revision": doc.current_revision_no,
                },
            )

        # 2. Fetch target historical revision and current faulty revision
        stmt_target = select(WeAIDocumentRevision).where(
            WeAIDocumentRevision.document_id == doc.id,
            WeAIDocumentRevision.revision_no == target_rev_no,
        )
        target_rev = (await session.execute(stmt_target)).scalar_one_or_none()
        if target_rev is None:
            raise RevisionError(
                f"Target historical revision {target_rev_no} not found for document '{doc.id}'.",
                code="NOT_FOUND",
                status_code=404,
            )

        faulty_rev = await cls._get_current_revision(session, doc)

        # 3. Fail-closed verification of target historical bytes in V2ObjectStore
        verified_bytes = verify_committed_revision_bytes(store, target_rev)

        now = ensure_utc(now_fn())
        new_rev_no = doc.current_revision_no + 1
        new_rev_id = uuid.uuid4()

        # 4. Update WeAIObjectRegistry reference count for shared checksum blob
        obj_reg = await session.get(WeAIObjectRegistry, target_rev.checksum_sha256)
        if obj_reg is not None:
            obj_reg.ref_count += 1
            obj_reg.gc_status = "ACTIVE"
            obj_reg.last_verified_at = now

        # 5. Insert new forward compensating WeAIDocumentRevision
        comp_rev = WeAIDocumentRevision(
            id=new_rev_id,
            document_id=doc.id,
            revision_no=new_rev_no,
            object_key=target_rev.object_key,
            checksum_sha256=target_rev.checksum_sha256,
            byte_size=len(verified_bytes),
            source_metadata={
                "compensating_rollback": True,
                "rollback_from_revision": faulty_rev.revision_no,
                "rollback_to_revision": target_rev.revision_no,
                "rollback_reason": reason,
            },
            commit_status=PublicationState.COMMITTED.value,
            committed_by=principal_id,
            committed_at=now,
        )
        session.add(comp_rev)
        await session.flush()

        # 6. Insert WeAICompensatingRevision lineage record
        comp_lineage = WeAICompensatingRevision(
            id=uuid.uuid4(),
            document_id=doc.id,
            faulty_revision_id=faulty_rev.id,
            compensating_revision_id=comp_rev.id,
            faulty_revision_no=faulty_rev.revision_no,
            compensating_revision_no=comp_rev.revision_no,
            rollback_reason=str(reason or "Compensating rollback"),
            initiated_by=str(principal_id),
            created_at=now,
        )
        session.add(comp_lineage)

        # 7. Update WeAIDocument current pointer
        doc.current_revision_id = comp_rev.id
        doc.current_revision_no = new_rev_no
        doc.updated_at = now

        # 8. Insert outbox event in same transaction
        outbox_event = insert_outbox_event(
            session=session,
            event_key=f"doc:{doc.id}:rev:{new_rev_no}",
            event_type="document.revision.rolled_back",
            aggregate_type="ar_document",
            aggregate_id=str(doc.id),
            payload={
                "document_id": str(doc.id),
                "revision_id": str(comp_rev.id),
                "revision_no": new_rev_no,
                "faulty_revision_no": faulty_rev.revision_no,
                "restored_from_revision_no": target_rev.revision_no,
                "checksum_sha256": comp_rev.checksum_sha256,
                "reason": reason,
                "initiated_by": principal_id,
                "committed_at": now.isoformat(),
            },
        )

        response_payload = {
            **_serialize_revision(comp_rev),
            "compensating_record_id": str(comp_lineage.id),
            "faulty_revision_no": faulty_rev.revision_no,
            "restored_from_revision_no": target_rev.revision_no,
            "target_revision": target_rev.revision_no,
            "rollback_reason": reason,
            "outbox_event_id": str(outbox_event.id),
            "outbox_event_key": outbox_event.event_key,
            "idempotent_replay": False,
        }

        if clean_idem_key and req_fingerprint:
            idem_record = WeAIIdempotencyRecord(
                id=uuid.uuid4(),
                principal_id=principal_id,
                operation_kind="rollback_document",
                idempotency_key=clean_idem_key,
                request_fingerprint=req_fingerprint,
                response_status_code=200,
                cached_response_json=response_payload,
                expires_at=now + IDEMPOTENCY_TTL,
                created_at=now,
            )
            session.add(idem_record)

        await session.commit()
        return response_payload
