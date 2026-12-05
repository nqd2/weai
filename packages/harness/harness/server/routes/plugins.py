"""Plugin inspection and live reload HTTP endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException

from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.server.errors import raise_http_for_error, resolve_owner_id
from harness.server.schemas import ReloadPluginsRequest, ServerState, ensure_started
from harness.server.serializers import describe_mounted_plugins


def build_plugins_router(state: ServerState) -> APIRouter:
    """Build APIRouter for /v1/plugins and /v1/plugins/reload endpoints."""
    router = APIRouter()

    @router.get('/v1/plugins')
    async def list_plugins(
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        resolved = state.harness_app.resolved
        return {
            'profile': resolved.profile_name,
            'execution_mode': resolved.execution_mode,
            'allow_code_plugins': resolved.allow_code_plugins,
            'plugins': describe_mounted_plugins(state.harness_app, owner_id),
        }

    @router.post('/v1/plugins/reload')
    async def reload_plugins(
        body: ReloadPluginsRequest | None = None,
        x_harness_owner: str | None = Header(default=None, alias='X-Harness-Owner'),
    ) -> dict[str, Any]:
        await ensure_started(state)
        owner_id = resolve_owner_id(x_harness_owner, state.default_owner_id)
        patch_result: dict[str, Any] | None = None
        skills_reloaded = False

        try:
            if body is not None and body.patch is not None:
                creator = state.harness_app.ctx.try_get(CREATOR_MODE_SERVICE)
                if creator is None:
                    raise HTTPException(status_code=400, detail='CreatorModeService is not mounted for live patching')
                patch_result = await creator.apply_profile_patch(body.patch)

            skill_service = state.harness_app.ctx.try_get(SKILL_SERVICE)
            if skill_service is not None and hasattr(skill_service, 'reload'):
                await skill_service.reload()
                skills_reloaded = True
        except Exception as exc:
            raise_http_for_error(exc)

        return {
            'reloaded': True,
            'skills_reloaded': skills_reloaded,
            'patch': patch_result,
            'plugins': describe_mounted_plugins(state.harness_app, owner_id),
        }

    return router
