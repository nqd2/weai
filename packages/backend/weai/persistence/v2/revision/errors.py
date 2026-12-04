"""Lookup and idempotency errors for revision operations."""

from __future__ import annotations

import uuid

from weai.persistence.v2.revision.state_machine import RevisionError


class DocumentNotFoundError(RevisionError):
    """Raised when a target document does not exist (HTTP 404)."""

    def __init__(self, document_id: uuid.UUID | str) -> None:
        super().__init__(
            f"Document '{document_id}' not found.",
            code="NOT_FOUND",
            status_code=404,
            retryable=False,
            details={"document_id": str(document_id)},
        )


class PreviewNotFoundError(RevisionError):
    """Raised when a target edit preview does not exist (HTTP 404)."""

    def __init__(self, preview_id: uuid.UUID | str) -> None:
        super().__init__(
            f"Preview '{preview_id}' not found.",
            code="NOT_FOUND",
            status_code=404,
            retryable=False,
            details={"preview_id": str(preview_id)},
        )


class IdempotencyConflictError(RevisionError):
    """Raised when an idempotency_key is reused with a different request payload (HTTP 409)."""

    def __init__(self, idempotency_key: str, operation: str) -> None:
        super().__init__(
            f"Idempotency key '{idempotency_key}' was already used with a different request payload for '{operation}'.",
            code="IDEMPOTENCY_CONFLICT",
            status_code=409,
            retryable=False,
            details={
                "legacy_code": "idempotency_key_reused",
                "idempotency_key": idempotency_key,
                "operation": operation,
            },
        )
