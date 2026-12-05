"""Shared FastAPI dependencies and helpers for Agent Runtime Document API V2 routers."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from weai.utils.auth import get_verified_user

from weai.persistence.v2.db import create_v2_async_engine, create_v2_sessionmaker
from weai.persistence.v2.models import utcnow
from weai.persistence.v2.revision.state_machine import RevisionError
from weai.persistence.v2.storage import V2ObjectStore

_v2_engine = None
_v2_sessionmaker = None
_v2_store_instance: V2ObjectStore | None = None


def get_v2_session_factory() -> async_sessionmaker[AsyncSession]:
    global _v2_engine, _v2_sessionmaker
    if _v2_sessionmaker is None:
        _v2_engine = create_v2_async_engine()
        _v2_sessionmaker = create_v2_sessionmaker(_v2_engine)
    return _v2_sessionmaker


async def get_v2_db() -> AsyncSession:
    factory = get_v2_session_factory()
    async with factory() as session:
        yield session


async def get_current_principal(user=Depends(get_verified_user)) -> str:
    """Use the same authenticated, verified identity as the product APIs."""
    return str(user.id)


def get_v2_store() -> V2ObjectStore:
    """Provides the V2ObjectStore instance for Revision Service operations."""
    global _v2_store_instance
    if _v2_store_instance is None:
        _v2_store_instance = V2ObjectStore()
    return _v2_store_instance


def _get_now_fn(request: Request) -> Any:
    """Allows deterministic clock injection in tests via app.state.now_fn or falls back to utcnow."""
    custom_now = getattr(request.app.state, "now_fn", None)
    return custom_now if callable(custom_now) else utcnow


def _raise_revision_http_error(exc: RevisionError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
