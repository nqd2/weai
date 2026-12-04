"""Audio router — TTS speech synthesis, STT transcription, realtime, and catalog endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from weai.routers.audio import catalog, config, realtime, stt, tts

router = APIRouter()
router.include_router(realtime.router)
router.include_router(config.router)
router.include_router(tts.router)
router.include_router(stt.router)
router.include_router(catalog.router)
