"""FastAPI router package for Agent Runtime Document API V2."""

from fastapi import APIRouter

from weai.persistence.v2.routers.documents import router as documents_router
from weai.persistence.v2.routers.ingestion import router as ingestion_router
from weai.persistence.v2.routers.revisions import router as revisions_router

router = APIRouter()
router.include_router(documents_router)
router.include_router(ingestion_router)
router.include_router(revisions_router)

__all__ = ["router"]
