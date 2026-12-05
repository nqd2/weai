from __future__ import annotations

from fastapi import APIRouter

from weai.routers.openai import completions, config, models, proxy

router = APIRouter()
router.include_router(config.router)
router.include_router(models.router)
router.include_router(completions.router)
router.include_router(proxy.router)
