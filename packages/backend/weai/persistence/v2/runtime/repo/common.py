"""Shared constants, exceptions, and deterministic helpers for V2AgentRepository."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

V2_ENGINE_TYPE = "weai.agent_runtime"
V2_ENGINE_VERSION = "v2"


async def begin_run_write(db: AsyncSession) -> None:
    """Serialize SQLite writers before reading; PostgreSQL uses row-level FOR UPDATE.

    Call before any query in a fresh session. SQLite ignores FOR UPDATE, so an
    immediate transaction must acquire its database write lock before state is
    read. The caller commits state and events together or rolls back on exit.
    """
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(text("BEGIN IMMEDIATE"))


class FencingTokenMismatchError(HTTPException):
    """Raised when a stale worker attempts to mutate state with an outdated fencing token."""

    def __init__(self, detail: str | dict[str, Any] = "Worker lease expired or fencing token superseded."):
        if isinstance(detail, str):
            detail = {"code": "fencing_token_mismatch", "message": detail}
        super().__init__(status_code=409, detail=detail)


def to_uuid(val: str | uuid.UUID | None, prefix: str = "id") -> uuid.UUID:
    """Converts a UUID or string identifier deterministically to uuid.UUID."""
    if isinstance(val, uuid.UUID):
        return val
    if not val:
        return uuid.uuid4()
    s = str(val).strip()
    try:
        return uuid.UUID(s)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_DNS, f"agent-runtime.v2.{prefix}:{s}")


def _ensure_aware(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


def _same_json_value(left: Any, right: Any) -> bool:
    """Strict recursive comparison where booleans and numbers are distinct."""
    if type(left) is not type(right):
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if isinstance(left, bool) or isinstance(right, bool):
                return False
            return left == right
        return False
    if isinstance(left, dict):
        if set(left.keys()) != set(right.keys()):
            return False
        return all(_same_json_value(left[k], right[k]) for k in left)
    if isinstance(left, list):
        if len(left) != len(right):
            return False
        return all(_same_json_value(a, b) for a, b in zip(left, right))
    return left == right


def canonical_parameters_hash(arguments: dict[str, Any]) -> str:
    """Computes deterministic 64-char SHA-256 hex digest of tool arguments."""
    canonical = json.dumps(
        arguments or {},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
