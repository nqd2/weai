from __future__ import annotations

from fastapi import APIRouter

from weai.routers.knowledge import base, directories, external, files, sync

router = APIRouter()
router.include_router(external.router)
router.include_router(files.router)
router.include_router(sync.router)
router.include_router(directories.router)
router.include_router(base.router)
