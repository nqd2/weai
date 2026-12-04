"""Audio configuration schemas and `/config` endpoints."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from weai.config.media import WHISPER_MODEL_AUTO_UPDATE
from weai.env import USE_SLIM
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.models.config import Config
from weai.routers.audio.stt import set_faster_whisper_model
from weai.utils.auth import get_admin_user

log = logging.getLogger(__name__)

router = APIRouter()

TTS_CONFIG_KEYS = {
    'OPENAI_API_BASE_URL': 'audio.tts.openai.api_base_url',
    'OPENAI_API_KEY': 'audio.tts.openai.api_key',
    'OPENAI_PARAMS': 'audio.tts.openai.params',
    'API_KEY': 'audio.tts.api_key',
    'ENGINE': 'audio.tts.engine',
    'MODEL': 'audio.tts.model',
    'VOICE': 'audio.tts.voice',
    'REALTIME_TTS_PROMPT_TEMPLATE': 'audio.tts.realtime.prompt_template',
    'SPLIT_ON': 'audio.tts.split_on',
    'AZURE_SPEECH_REGION': 'audio.tts.azure.speech_region',
    'AZURE_SPEECH_BASE_URL': 'audio.tts.azure.speech_base_url',
    'AZURE_SPEECH_OUTPUT_FORMAT': 'audio.tts.azure.speech_output_format',
    'MISTRAL_API_KEY': 'audio.tts.mistral.api_key',
    'MISTRAL_API_BASE_URL': 'audio.tts.mistral.api_base_url',
}

REALTIME_CONFIG_KEYS = {
    'ENABLED': 'audio.realtime.enabled',
    'PROVIDER': 'audio.realtime.provider',
    'AUTH_TYPE': 'audio.realtime.auth_type',
    'OPENAI_API_BASE_URL': 'audio.realtime.openai.api_base_url',
    'OPENAI_API_KEY': 'audio.realtime.openai.api_key',
    'MODEL': 'audio.realtime.model',
    'VOICE': 'audio.realtime.voice',
    'TRANSCRIPTION_MODEL': 'audio.realtime.transcription_model',
    'INPUT_PARAMS': 'audio.realtime.input_params',
    'REALTIME_CALL_PROMPT_TEMPLATE': 'audio.realtime.prompt_template',
}

STT_CONFIG_KEYS = {
    'OPENAI_API_BASE_URL': 'audio.stt.openai.api_base_url',
    'OPENAI_API_KEY': 'audio.stt.openai.api_key',
    'OPENAI_API_REQUEST_FORMAT': 'audio.stt.openai.api_request_format',
    'ENGINE': 'audio.stt.engine',
    'MODEL': 'audio.stt.model',
    'SUPPORTED_CONTENT_TYPES': 'audio.stt.supported_content_types',
    'ALLOWED_EXTENSIONS': 'audio.stt.allowed_extensions',
    'WHISPER_MODEL': 'audio.stt.whisper_model',
    'DEEPGRAM_API_KEY': 'audio.stt.deepgram.api_key',
    'AZURE_API_KEY': 'audio.stt.azure.api_key',
    'AZURE_REGION': 'audio.stt.azure.region',
    'AZURE_LOCALES': 'audio.stt.azure.locales',
    'AZURE_BASE_URL': 'audio.stt.azure.base_url',
    'AZURE_MAX_SPEAKERS': 'audio.stt.azure.max_speakers',
    'MISTRAL_API_KEY': 'audio.stt.mistral.api_key',
    'MISTRAL_API_BASE_URL': 'audio.stt.mistral.api_base_url',
    'MISTRAL_USE_CHAT_COMPLETIONS': 'audio.stt.mistral.use_chat_completions',
}


async def get_config_values(key_map: dict[str, str]) -> dict:
    values = await Config.get_many(*key_map.values())
    return {field: values[storage_key] for field, storage_key in key_map.items() if storage_key in values}


def config_updates(data: dict, key_map: dict[str, str]) -> dict:
    return {key_map[field]: value for field, value in data.items() if field in key_map}


class TTSConfigForm(BaseModel):
    OPENAI_API_BASE_URL: str
    OPENAI_API_KEY: str
    OPENAI_PARAMS: Optional[dict] = None
    API_KEY: str
    ENGINE: str
    MODEL: str
    VOICE: str
    REALTIME_TTS_PROMPT_TEMPLATE: Optional[str] = None
    SPLIT_ON: str
    AZURE_SPEECH_REGION: str
    AZURE_SPEECH_BASE_URL: str
    AZURE_SPEECH_OUTPUT_FORMAT: str
    MISTRAL_API_KEY: str
    MISTRAL_API_BASE_URL: str


class STTConfigForm(BaseModel):
    OPENAI_API_BASE_URL: str
    OPENAI_API_KEY: str
    OPENAI_API_REQUEST_FORMAT: str = 'multipart'
    ENGINE: str
    MODEL: str
    SUPPORTED_CONTENT_TYPES: list[str] = []
    ALLOWED_EXTENSIONS: list[str] = []
    WHISPER_MODEL: str
    DEEPGRAM_API_KEY: str
    AZURE_API_KEY: str
    AZURE_REGION: str
    AZURE_LOCALES: str
    AZURE_BASE_URL: str
    AZURE_MAX_SPEAKERS: str
    MISTRAL_API_KEY: str
    MISTRAL_API_BASE_URL: str
    MISTRAL_USE_CHAT_COMPLETIONS: bool


class RealtimeConfigForm(BaseModel):
    ENABLED: bool = False
    PROVIDER: Literal['openai', 'azure'] = 'openai'
    AUTH_TYPE: Literal['api_key', 'microsoft_entra_id'] = 'api_key'
    OPENAI_API_BASE_URL: str = 'https://api.openai.com/v1'
    OPENAI_API_KEY: str = ''
    MODEL: str = Field(default='gpt-realtime-2.1-mini', min_length=1, max_length=200)
    VOICE: str = Field(default='marin', min_length=1, max_length=200)
    TRANSCRIPTION_MODEL: str = Field(default='gpt-transcribe', min_length=1, max_length=200)
    INPUT_PARAMS: Optional[dict] = None
    REALTIME_CALL_PROMPT_TEMPLATE: Optional[str] = None


class AudioConfigUpdateForm(BaseModel):
    tts: TTSConfigForm
    stt: STTConfigForm
    realtime: Optional[RealtimeConfigForm] = None


@router.get('/config')
async def get_audio_config(request: Request, user=Depends(get_admin_user)):
    return {
        'realtime': await get_config_values(REALTIME_CONFIG_KEYS),
        'tts': await get_config_values(TTS_CONFIG_KEYS),
        'stt': await get_config_values(STT_CONFIG_KEYS),
    }


@router.post('/config/update')
async def update_audio_config(request: Request, form_data: AudioConfigUpdateForm, user=Depends(get_admin_user)):
    if USE_SLIM:
        current = await Config.get_many('audio.stt.engine', 'audio.tts.engine')
        if form_data.stt.ENGINE == '' and current.get('audio.stt.engine') != '':
            raise HTTPException(400, 'Local Whisper is unavailable in slim. Select an external speech-to-text engine.')
        if form_data.tts.ENGINE == 'transformers' and current.get('audio.tts.engine') != 'transformers':
            raise HTTPException(400, 'Local TTS is unavailable in slim. Select an external text-to-speech engine.')
    await Config.upsert(
        {
            **(
                config_updates(form_data.realtime.model_dump(exclude_unset=True), REALTIME_CONFIG_KEYS)
                if form_data.realtime
                else {}
            ),
            **config_updates(form_data.tts.model_dump(exclude_unset=True), TTS_CONFIG_KEYS),
            **config_updates(form_data.stt.model_dump(exclude_unset=True), STT_CONFIG_KEYS),
        }
    )

    if form_data.stt.ENGINE == '' and not USE_SLIM:
        request.app.state.faster_whisper_model = await asyncio.to_thread(
            set_faster_whisper_model, form_data.stt.WHISPER_MODEL, WHISPER_MODEL_AUTO_UPDATE
        )
    else:
        request.app.state.faster_whisper_model = None

    config = await get_audio_config(request, user)
    await publish_event(
        request,
        EVENTS.CONFIG_UPDATED,
        actor=user,
        subject_id='audio',
        data={
            'tts_engine': config.get('tts', {}).get('ENGINE'),
            'stt_engine': config.get('stt', {}).get('ENGINE'),
        },
    )
    return config
