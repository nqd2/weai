"""HTTP exception mapping and request header/cursor parsing helpers."""

from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException

from harness.plugins.agent_loop.config import RunStateConflictError
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    SessionNotFoundError,
    StorageAccessError,
)


def raise_http_for_error(exc: Exception) -> NoReturn:
    """Translate domain exceptions into FastAPI HTTPException responses."""
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, (KeyError, SessionNotFoundError, RunNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (PermissionError, StorageAccessError)):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            BindingMismatchError,
            IdempotencyConflictError,
            QuarantinedInvocationError,
            RunStateConflictError,
        ),
    ):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=str(exc)) from exc


def resolve_owner_id(x_harness_owner: str | None, default_owner_id: str) -> str:
    """Resolve authenticated owner_id from X-Harness-Owner header or default."""
    if x_harness_owner and x_harness_owner.strip():
        return x_harness_owner.strip()
    return default_owner_id


def parse_after_sequence(after_sequence: int | None, last_event_id: str | None) -> int:
    """Parse and validate SSE replay cursor from query arg and Last-Event-ID header."""
    parsed_last = 0
    if last_event_id is not None and last_event_id.strip():
        try:
            parsed_last = int(last_event_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail='Invalid Last-Event-ID header') from exc
        if parsed_last < 0:
            raise HTTPException(status_code=400, detail='Last-Event-ID must be >= 0')
    return max(after_sequence or 0, parsed_last)
