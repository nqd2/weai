"""V2 AgentRuntime tool retry policy, error classification, and quarantine execution."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException

from weai.persistence.v2.tools.common import DocumentToolError
from weai.persistence.v2.tools.cursor import CursorValidationError
from weai.persistence.v2.tools.pagination import OutputBudgetTooSmallError

from .repository import FencingTokenMismatchError, V2AgentRepository

READ_ONLY_V2_TOOLS: frozenset[str] = frozenset(
    {
        "inspect_document",
        "read_document_range",
        "read_spreadsheet_range",
        "search_document",
        "get_document_task",
    }
)

IDEMPOTENT_MUTATION_V2_TOOLS: frozenset[str] = frozenset(
    {
        "execute_document_analysis",
        "start_document_summary",
        "export_document",
        "propose_document_edit",
    }
)

NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "FORBIDDEN",
        "UNAUTHORIZED",
        "DOCUMENT_NOT_FOUND",
        "REVISION_NOT_FOUND",
        "TASK_NOT_FOUND",
        "INVALID_ARGUMENT",
        "UNSUPPORTED_FORMAT",
        "UNSUPPORTED_EDIT_OPERATION",
        "OUTPUT_BUDGET_TOO_SMALL",
        "CURSOR_INVALID",
        "CURSOR_EXPIRED",
        "CURSOR_SCOPE_MISMATCH",
        "CURSOR_BUILD_RETIRED",
        "INDEX_NOT_READY",
        "INDEX_FAILED",
    }
)

TRANSIENT_EXCEPTIONS: tuple[type[BaseException], ...] = (
    ConnectionError,
    TimeoutError,
    asyncio.TimeoutError,
    OSError,
)


def is_read_only_v2_tool(tool_name: str) -> bool:
    """Returns True if the tool is a read-only V2 document tool safe for automatic retry."""
    return tool_name in READ_ONLY_V2_TOOLS


def is_idempotent_v2_tool(tool_name: str) -> bool:
    """Returns True if the tool is either read-only or uses an internal idempotency ledger."""
    return tool_name in READ_ONLY_V2_TOOLS or tool_name in IDEMPOTENT_MUTATION_V2_TOOLS


def is_non_retryable_tool_error(exc: BaseException) -> bool:
    """Returns True when an error is an auth, validation, cursor, or permanent domain error."""
    if isinstance(
        exc,
        (
            DocumentToolError,
            CursorValidationError,
            OutputBudgetTooSmallError,
            ValueError,
            TypeError,
            KeyError,
            PermissionError,
        ),
    ):
        return True
    if isinstance(exc, HTTPException):
        if exc.status_code in (400, 401, 403, 404, 409, 413, 422):
            return True
        if isinstance(exc.detail, dict) and exc.detail.get("code") in NON_RETRYABLE_ERROR_CODES:
            return True
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code in NON_RETRYABLE_ERROR_CODES:
        return True
    return False


def is_transient_connection_error(exc: BaseException) -> bool:
    """Returns True only for genuine transient connection/timeout failures."""
    if is_non_retryable_tool_error(exc):
        return False
    if isinstance(exc, TRANSIENT_EXCEPTIONS):
        return True
    transient_flag = getattr(exc, "transient", False)
    return bool(transient_flag)


async def execute_v2_tool_with_retry(
    repository: V2AgentRepository,
    run_id: str | uuid.UUID,
    *,
    call_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    tool_fn: Callable[..., Awaitable[Any]],
    external_side_effect: bool | None = None,
    idempotency_key: str | None = None,
    max_retries: int = 3,
    base_delay_seconds: float = 0.01,
    worker_id: str | None = None,
    fencing_token: int | None = None,
) -> Any:
    """Executes a tool call under M3.5 retry and quarantine rules:

    1. Read-only V2 tools (`inspect_document`, `read_document_range`, `read_spreadsheet_range`,
       `search_document`, `get_document_task`) retry up to `max_retries` (default 3) times with
       exponential backoff on transient connection/timeout errors (`ConnectionError`, `TimeoutError`, `OSError`).
    2. Auth (`FORBIDDEN`), validation (`INVALID_ARGUMENT`, `OUTPUT_BUDGET_TOO_SMALL`), cursor,
       and permanent domain errors NEVER retry.
    3. External tools with potential side effects (`external_side_effect=True` or non-V2 mutating tools)
       never retry blindly on ambiguous/timeout failures; instead they quarantine the invocation
       (`status='unknown'`, `quarantined=True`) and pause the run until reconciled.
    """
    read_only = is_read_only_v2_tool(tool_name)
    is_external = (
        external_side_effect
        if external_side_effect is not None
        else (not is_idempotent_v2_tool(tool_name))
    )
    retry_safe = read_only and not is_external

    invocation, acquired = await repository.begin_tool_call(
        run_id,
        call_id=call_id,
        tool_name=tool_name,
        arguments=arguments,
        idempotency_key=idempotency_key,
        retry_safe=retry_safe,
        worker_id=worker_id,
        fencing_token=fencing_token,
    )
    if not acquired:
        if invocation.status in ("completed", "succeeded") and invocation.result_excerpt is not None:
            try:
                return json.loads(invocation.result_excerpt)
            except ValueError:
                return invocation.result_excerpt
        raise HTTPException(
            status_code=409,
            detail={
                "code": "duplicate_tool_invocation",
                "message": "Tool invocation is already running or completed.",
            },
        )

    allowed_retries = max(0, int(max_retries)) if retry_safe else 0
    attempt = 0

    while True:
        attempt += 1
        try:
            result = await tool_fn(**arguments)
            await repository.complete_tool_call(
                run_id,
                call_id,
                result,
                worker_id=worker_id,
                fencing_token=fencing_token,
            )
            return result
        except BaseException as exc:
            if isinstance(exc, FencingTokenMismatchError):
                raise

            # Check if this is a transient error on a read-only V2 tool
            if retry_safe and is_transient_connection_error(exc) and attempt <= allowed_retries:
                delay = max(0.0, float(base_delay_seconds)) * (2 ** (attempt - 1))
                if delay > 0:
                    await asyncio.sleep(delay)
                continue

            # Determine if this failure has an uncertain external side-effect outcome
            uncertain = bool(
                getattr(exc, "uncertain", False)
                or (is_external and is_transient_connection_error(exc))
            )
            error_payload = {
                "code": getattr(exc, "code", type(exc).__name__),
                "message": str(exc),
                "attempts": attempt,
            }
            await repository.fail_tool_call(
                run_id,
                call_id,
                error_payload,
                uncertain=uncertain,
                worker_id=worker_id,
                fencing_token=fencing_token,
            )
            raise
