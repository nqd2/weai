from __future__ import annotations

from fastapi import APIRouter

from weai.routers.chats import (
    config,
    crud,
    fork_clone,
    listing,
    messages,
    stats_export,
    tags_folders,
)

router = APIRouter()
# Static paths (/config, /stats/*, /list, /search, /archived, /pinned, /all*, /tags, /folder/*)
# MUST be registered before /{id} wildcard routes in crud.
router.include_router(config.router)
router.include_router(stats_export.router)
router.include_router(listing.router)
router.include_router(tags_folders.router)
router.include_router(messages.router)
router.include_router(fork_clone.router)
router.include_router(crud.router)
