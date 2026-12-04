"""Shared helpers and exceptions for AgentRepository persistence mixins."""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import HTTPException

from ..models import AgentTurn, utcnow


def _utc_datetime(value: dt.datetime) -> dt.datetime:
    # SQLite drops timezone information from stored UTC timestamps.
    return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value


class StaleRunError(HTTPException):
    def __init__(self):
        super().__init__(status_code=409, detail='Agent run claim is no longer current.')


def _require_current_run(turn: AgentTurn, run_attempt: int) -> None:
    if (
        type(run_attempt) is not int or turn.attempts != run_attempt or turn.status != 'running'
        or turn.cancel_requested or turn.lease_until is None or _utc_datetime(turn.lease_until) <= utcnow()
    ):
        raise StaleRunError()


def _same_json_value(left: Any, right: Any) -> bool:
    """Compare JSON values without treating booleans as numbers."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_json_value(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same_json_value(a, b) for a, b in zip(left, right))
    return left == right
