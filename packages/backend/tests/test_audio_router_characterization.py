"""Characterization tests for the audio router (config, transcoding/splitting, TTS/STT dispatch, catalog)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

from weai.models.config import Config
from weai.routers import audio as audio_router
from weai.utils.auth import get_admin_user, get_verified_user


def _make_admin():
    return SimpleNamespace(id='admin-1', role='admin', name='Admin', email='admin@example.com')


def _build_client(user=None):
    app = FastAPI()
    app.state.faster_whisper_model = None
    app.include_router(audio_router.router, prefix='/api/v1/audio')
    actor = user or _make_admin()
    app.dependency_overrides[get_verified_user] = lambda: actor
    app.dependency_overrides[get_admin_user] = lambda: actor
    return TestClient(app)


def test_audio_config_get_and_update(monkeypatch):
    cfg = {
        'audio.tts.engine': 'openai',
        'audio.tts.model': 'tts-1',
        'audio.tts.voice': 'alloy',
        'audio.tts.openai.api_base_url': 'https://api.openai.com/v1',
        'audio.tts.openai.api_key': 'sk-test',
        'audio.tts.openai.params': {},
        'audio.tts.api_key': '',
        'audio.tts.realtime.prompt_template': '',
        'audio.tts.split_on': 'punctuation',
        'audio.tts.azure.speech_region': '',
        'audio.tts.azure.speech_base_url': '',
        'audio.tts.azure.speech_output_format': '',
        'audio.tts.mistral.api_key': '',
        'audio.tts.mistral.api_base_url': '',
        'audio.stt.engine': 'openai',
        'audio.stt.model': 'whisper-1',
        'audio.stt.openai.api_base_url': 'https://api.openai.com/v1',
        'audio.stt.openai.api_key': 'sk-test',
        'audio.stt.openai.api_request_format': '',
        'audio.stt.supported_content_types': ['audio/*'],
        'audio.stt.allowed_extensions': ['mp3', 'wav'],
        'audio.stt.whisper_model': 'base',
        'audio.stt.deepgram.api_key': '',
        'audio.stt.azure.api_key': '',
        'audio.stt.azure.region': '',
        'audio.stt.azure.locales': '',
        'audio.stt.azure.base_url': '',
        'audio.stt.azure.max_speakers': '',
        'audio.stt.mistral.api_key': '',
        'audio.stt.mistral.api_base_url': '',
        'audio.stt.mistral.use_chat_completions': False,
        'audio.realtime.enabled': False,
        'audio.realtime.provider': 'openai',
        'audio.realtime.auth_type': 'bearer',
        'audio.realtime.openai.api_base_url': 'https://api.openai.com/v1',
        'audio.realtime.openai.api_key': '',
        'audio.realtime.model': 'gpt-4o-realtime-preview',
        'audio.realtime.voice': 'alloy',
        'audio.realtime.transcription_model': 'whisper-1',
        'audio.realtime.input_params': {},
        'audio.realtime.prompt_template': '',
    }

    async def fake_get_many(*keys):
        return {k: cfg[k] for k in keys if k in cfg}

    upsert_mock = AsyncMock()
    monkeypatch.setattr(Config, 'get_many', fake_get_many)
    monkeypatch.setattr(Config, 'upsert', upsert_mock)

    client = _build_client(_make_admin())

    get_resp = client.get('/api/v1/audio/config')
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body['tts']['ENGINE'] == 'openai'
    assert body['stt']['ENGINE'] == 'openai'
    assert 'realtime' in body

    update_resp = client.post(
        '/api/v1/audio/config/update',
        json={
            'tts': {
                'OPENAI_API_BASE_URL': 'https://api.openai.com/v1',
                'OPENAI_API_KEY': 'sk-new',
                'API_KEY': '',
                'ENGINE': 'openai',
                'MODEL': 'tts-1-hd',
                'VOICE': 'nova',
                'SPLIT_ON': 'punctuation',
                'AZURE_SPEECH_REGION': '',
                'AZURE_SPEECH_BASE_URL': '',
                'AZURE_SPEECH_OUTPUT_FORMAT': '',
                'MISTRAL_API_KEY': '',
                'MISTRAL_API_BASE_URL': '',
            },
            'stt': {
                'OPENAI_API_BASE_URL': 'https://api.openai.com/v1',
                'OPENAI_API_KEY': 'sk-new',
                'ENGINE': 'openai',
                'MODEL': 'whisper-1',
                'SUPPORTED_CONTENT_TYPES': ['audio/*'],
                'WHISPER_MODEL': 'base',
                'DEEPGRAM_API_KEY': '',
                'AZURE_API_KEY': '',
                'AZURE_REGION': '',
                'AZURE_LOCALES': '',
                'AZURE_BASE_URL': '',
                'AZURE_MAX_SPEAKERS': '',
                'MISTRAL_API_KEY': '',
                'MISTRAL_API_BASE_URL': '',
                'MISTRAL_USE_CHAT_COMPLETIONS': False,
            },
        },
    )
    assert update_resp.status_code == 200
    upsert_mock.assert_awaited_once()


def test_audio_speech_validation_and_catalog(monkeypatch):
    async def fake_get(key, default=None):
        mapping = {
            'audio.tts.engine': 'openai',
            'audio.tts.model': 'tts-1',
            'audio.tts.openai.api_base_url': 'https://api.openai.com/v1',
            'audio.tts.openai.api_key': 'sk-test',
        }
        return mapping.get(key, default)

    monkeypatch.setattr(Config, 'get', fake_get)
    client = _build_client(_make_admin())

    models_resp = client.get('/api/v1/audio/models')
    assert models_resp.status_code == 200
    model_ids = [m['id'] for m in models_resp.json()['models']]
    assert 'tts-1' in model_ids

    voices_resp = client.get('/api/v1/audio/voices')
    assert voices_resp.status_code == 200
    voice_ids = [v['id'] for v in voices_resp.json()['voices']]
    assert 'alloy' in voice_ids

    # Unsupported engine returns 400
    async def fake_bad_engine(key, default=None):
        if key == 'audio.tts.engine':
            return 'nonexistent-engine'
        return default

    monkeypatch.setattr(Config, 'get', fake_bad_engine)
    bad_resp = client.post('/api/v1/audio/speech', json={'input': 'hello', 'voice': 'alloy'})
    assert bad_resp.status_code == 400
    assert 'Unsupported TTS engine' in bad_resp.json()['detail']


def test_audio_transcription_rejects_unsupported_mime_and_extension(monkeypatch):
    async def fake_get(key, default=None):
        if key == 'audio.stt.supported_content_types':
            return ['audio/mpeg']
        if key == 'audio.stt.allowed_extensions':
            return ['mp3']
        return default

    monkeypatch.setattr(Config, 'get', fake_get)
    client = _build_client(_make_admin())

    bad_mime = client.post(
        '/api/v1/audio/transcriptions',
        files={'file': ('clip.mp3', b'fake-bytes', 'text/plain')},
    )
    assert bad_mime.status_code == 400

    bad_ext = client.post(
        '/api/v1/audio/transcriptions',
        files={'file': ('clip.exe', b'fake-bytes', 'audio/mpeg')},
    )
    assert bad_ext.status_code == 400
    assert bad_ext.json()['detail'] == 'Invalid audio file extension'
