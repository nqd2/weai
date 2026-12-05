"""FastAPI router registration for harness.server."""

from __future__ import annotations

from fastapi import FastAPI

from harness.server.routes.plugins import build_plugins_router
from harness.server.routes.runs import build_runs_router
from harness.server.routes.sessions import build_sessions_router
from harness.server.schemas import ServerState


def register_routes(fastapi_app: FastAPI, state: ServerState) -> None:
    """Mount session, run, and plugin routers onto the FastAPI application."""
    fastapi_app.include_router(build_sessions_router(state))
    fastapi_app.include_router(build_runs_router(state))
    fastapi_app.include_router(build_plugins_router(state))
