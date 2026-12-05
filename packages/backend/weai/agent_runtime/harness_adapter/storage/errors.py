"""HTTPException-backed domain error classes for WeAI PostgreSQL harness storage."""

from __future__ import annotations

from fastapi import HTTPException


class StorageAccessError(HTTPException, PermissionError):
    """Raised when an owner_id does not match the persisted resource owner."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=403, detail={'code': 'storage_access_denied', 'message': message})
        PermissionError.__init__(self, message)


class SessionNotFoundError(HTTPException, KeyError):
    """Raised when referencing a session_id that does not exist."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=404, detail={'code': 'session_not_found', 'message': message})
        KeyError.__init__(self, message)


class RunNotFoundError(HTTPException, KeyError):
    """Raised when referencing a run_id that does not exist."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=404, detail={'code': 'run_not_found', 'message': message})
        KeyError.__init__(self, message)


class BindingMismatchError(HTTPException, ValueError):
    """Raised when a ConversationEngineBinding or RunBinding conflicts with persisted state."""

    def __init__(self, message: str, *, code: str = 'runtime_binding_mismatch') -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': code, 'message': message})
        ValueError.__init__(self, message)


class IdempotencyConflictError(HTTPException, ValueError):
    """Raised when an idempotency key or unique invocation key is reused with different inputs."""

    def __init__(self, message: str, *, code: str = 'idempotency_key_reused') -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': code, 'message': message})
        ValueError.__init__(self, message)


class QuarantinedInvocationError(HTTPException, RuntimeError):
    """Raised when execution or transition is blocked by an outcome_unknown tool invocation."""

    is_quarantined: bool = True

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'tool_outcome_unknown', 'message': message})
        RuntimeError.__init__(self, message)


class LeaseConflictError(HTTPException, RuntimeError):
    """Raised when attempting to acquire a lease currently held by another active owner."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'lease_conflict', 'message': message})
        RuntimeError.__init__(self, message)


class StaleFenceError(HTTPException, RuntimeError):
    """Raised when a lease heartbeat or status update carries an expired or stale fencing token."""

    def __init__(self, message: str) -> None:
        HTTPException.__init__(self, status_code=409, detail={'code': 'stale_fencing_token', 'message': message})
        RuntimeError.__init__(self, message)
