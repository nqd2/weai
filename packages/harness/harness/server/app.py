"""FastAPI runtime server exposing the canonical harness session, run, SSE, and plugin endpoints."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from harness.bootstrap import HarnessApp
from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, ProfileSpec
from harness.plugins.models import assert_not_ollama
from harness.seams.model import MODEL_SERVICE
from harness.server.config_builder import build_configured_harness_app
from harness.server.routes import register_routes
from harness.server.schemas import ServerState


def create_app(
    *,
    app: HarnessApp | None = None,
    profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = 'local_coding',
    user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
    registry: ConfigRegistry | None = None,
    workspace: str | Path | None = None,
    default_owner_id: str = 'local-user',
    default_model: str | None = None,
) -> FastAPI:
    """Create a FastAPI application exposing the canonical harness runtime HTTP/SSE contract."""
    if app is not None:
        harness_app = app
    else:
        harness_app = build_configured_harness_app(
            profile=profile,
            user_patch=user_patch,
            runtime_overlay=runtime_overlay,
            registry=registry,
            workspace=workspace,
            model=default_model,
        )

    if default_model:
        assert_not_ollama(model=default_model)

    state = ServerState(
        harness_app=harness_app,
        default_owner_id=default_owner_id,
        default_model=default_model,
    )

    @asynccontextmanager
    async def lifespan(_fastapi_app: FastAPI) -> AsyncIterator[None]:
        started_here = not harness_app._started
        if started_here:
            await harness_app.start()
        try:
            yield
        finally:
            if started_here:
                await harness_app.close()

    fastapi_app = FastAPI(title='Mini-Hermes Harness Runtime', version='0.1.0', lifespan=lifespan)
    fastapi_app.state.harness_state = state
    fastapi_app.state.harness_app = harness_app
    # Ensure MODEL_SERVICE check stays clean for callers inspecting state
    _ = MODEL_SERVICE

    register_routes(fastapi_app, state)
    return fastapi_app
