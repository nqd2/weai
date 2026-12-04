from __future__ import annotations

from fastapi import APIRouter

from weai.routers.tools import crud, history, valves

router = APIRouter()
router.include_router(crud.router)
router.include_router(valves.router)
router.include_router(history.router)
