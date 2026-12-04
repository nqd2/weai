from __future__ import annotations

from fastapi import APIRouter

from weai.routers.retrieval import admin, config, process, query

router = APIRouter()
router.include_router(config.router)
router.include_router(process.router)
router.include_router(query.router)
router.include_router(admin.router)
