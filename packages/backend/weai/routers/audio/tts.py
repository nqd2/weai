"""Text-to-speech (TTS) synthesis engines and `/speech` endpoint."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import io
import logging
import os
import uuid
import wave
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiofiles
import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse

from weai.config.media import ELEVENLABS_API_BASE_URL
from weai.config.paths_storage import CACHE_DIR
from weai.config.prompts import DEFAULT_REALTIME_TTS_PROMPT_TEMPLATE
from weai.constants import ERROR_MESSAGES
from weai.env import (
    AIOHTTP_CLIENT_SESSION_SSL,
    ENABLE_FORWARD_USER_INFO_HEADERS,
    USE_SLIM,
)
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.models.config import Config
from weai.routers.audio.catalog import get_available_voices
from weai.routers.audio.transcoding import transcode_audio_to_mp3
from weai.utils.access_control import has_permission
from weai.utils.auth import get_verified_user
from weai.utils.headers import include_user_info_headers
from weai.utils.json_codec import JSONCodec
from weai.utils.session_pool import get_session

log = logging.getLogger(__name__)

router = APIRouter()

SPEECH_CACHE_DIR = CACHE_DIR / 'audio' / 'speech'
SPEECH_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def load_speech_pipeline(request):
    if USE_SLIM:
        raise HTTPException(503, 'Configure an external text-to-speech engine. Local TTS is unavailable in slim.')
    from datasets import load_dataset
    from transformers import pipeline

    if request.app.state.speech_synthesiser is None:
        request.app.state.speech_synthesiser = pipeline('text-to-speech', 'microsoft/speecht5_tts')

    if request.app.state.speech_speaker_embeddings_dataset is None:
        request.app.state.speech_speaker_embeddings_dataset = load_dataset(
            'Matthijs/cmu-arctic-xvectors', split='validation'
        )


async def _raise_tts_error(exc: Exception, r=None) -> None:
    """Raise a standardised HTTPException from a TTS provider failure."""
    if isinstance(exc, HTTPException):
        raise exc
    code = r.status if r is not None and r.status >= 400 else 500
    detail = 'WeAI: Server Connection Error'
    if r is not None:
        try:
            res = await r.json()
            if 'error' in res:
                msg = res['error']
                detail = f'External: {msg.get("message", msg) if isinstance(msg, dict) else msg}'
            elif 'message' in res:
                detail = f'External: {res["message"]}'
        except Exception:
            detail = f'External: {exc}'
    raise HTTPException(status_code=code, detail=detail)


async def _write_tts_cache(
    file_path: Path,
    audio: bytes,
    body_path: Path,
    payload: dict,
    content_type: str = 'audio/mpeg',
) -> None:
    """Persist audio + request metadata to the speech cache."""
    if USE_SLIM:
        mime_type = content_type.split(';')[0].strip().lower()
        if mime_type not in {
            'audio/mpeg',
            'audio/mp3',
            'audio/wav',
            'audio/x-wav',
            'audio/ogg',
            'audio/opus',
            'audio/webm',
            'audio/flac',
            'audio/aac',
            'audio/mp4',
        }:
            raise HTTPException(
                502,
                f'TTS returned unsupported format {mime_type}. Configure the provider to return MP3, WAV, Ogg, or another browser-playable audio format.',
            )
        async with aiofiles.open(file_path.with_suffix('.mime'), 'w') as f:
            await f.write(content_type)
    async with aiofiles.open(file_path, 'wb') as f:
        await f.write(audio)
    async with aiofiles.open(body_path, 'w') as f:
        await f.write(JSONCodec.dumps(payload))


async def _tts_openai(request, payload, file_path, file_body_path, user):
    """Generate speech via an OpenAI-compatible TTS endpoint."""
    payload['model'] = await Config.get('audio.tts.model')
    if not payload.get('voice'):
        payload['voice'] = await Config.get('audio.tts.voice')
    payload = {**payload, **(await Config.get('audio.tts.openai.params') or {})}
    api_key = await Config.get('audio.tts.openai.api_key')
    api_base_url = await Config.get('audio.tts.openai.api_base_url')

    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {api_key}',
    }
    if ENABLE_FORWARD_USER_INFO_HEADERS:
        headers = include_user_info_headers(headers, user)

    r = None
    try:
        session = await get_session()
        r = await session.post(
            url=f'{api_base_url}/audio/speech',
            json=payload,
            headers=headers,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        )
        r.raise_for_status()

        audio_data = await r.read()
        content_type = r.headers.get('Content-Type', 'audio/mpeg')

        if USE_SLIM:
            await _write_tts_cache(file_path, audio_data, file_body_path, payload, content_type)
            return FileResponse(file_path, media_type=content_type)

        if not await asyncio.to_thread(transcode_audio_to_mp3, audio_data, content_type, file_path):
            async with aiofiles.open(file_path, 'wb') as f:
                await f.write(audio_data)

        async with aiofiles.open(file_body_path, 'w') as f:
            await f.write(JSONCodec.dumps(payload))

        return FileResponse(file_path)
    except Exception as exc:
        log.exception(exc)
        await _raise_tts_error(exc, r)


async def _tts_openai_realtime(request, payload, file_path, file_body_path, user):
    """Generate speech via the OpenAI Realtime API."""
    api_key = await Config.get('audio.tts.openai.api_key')
    if not isinstance(api_key, str) or not api_key.strip():
        raise HTTPException(400, 'Configure an OpenAI Realtime API key.')
    url = urlsplit(payload['api_base_url'])
    ws_url = urlunsplit(
        (
            'wss' if url.scheme == 'https' else 'ws',
            url.netloc,
            f'{url.path}/realtime',
            urlencode({'model': payload['model']}),
            '',
        )
    )
    headers = {'Authorization': f'Bearer {api_key}'}
    if ENABLE_FORWARD_USER_INFO_HEADERS:
        headers = include_user_info_headers(headers, user)

    try:
        async with asyncio.timeout(120):
            session = await get_session()
            async with asyncio.timeout(15):
                ws = await session.ws_connect(ws_url, headers=headers, ssl=AIOHTTP_CLIENT_SESSION_SSL)
            async with ws:
                pcm = bytearray()
                response_id = None
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.ERROR:
                        raise HTTPException(502, 'OpenAI Realtime WebSocket failed.')
                    if message.type != aiohttp.WSMsgType.TEXT:
                        continue
                    event = message.json()
                    event_type = event['type']
                    if event_type == 'error':
                        # Provider messages may contain input text or credentials.
                        raise HTTPException(502, 'OpenAI Realtime rejected synthesis. Check the model, voice, and key.')
                    if event_type == 'session.created':
                        await ws.send_json(
                            {
                                'type': 'session.update',
                                'session': {
                                    'type': 'realtime',
                                    'output_modalities': ['audio'],
                                    'audio': {
                                        'input': {'turn_detection': None, 'transcription': None},
                                        'output': {
                                            'format': {'type': 'audio/pcm', 'rate': 24000},
                                            'voice': payload['voice'],
                                        },
                                    },
                                    'tools': [],
                                    'tool_choice': 'none',
                                    'instructions': payload['instructions'],
                                },
                            }
                        )
                    elif event_type == 'session.updated':
                        await ws.send_json(
                            {
                                'type': 'response.create',
                                'response': {
                                    'conversation': 'none',
                                    'output_modalities': ['audio'],
                                    'tools': [],
                                    'tool_choice': 'none',
                                    'instructions': payload['instructions'],
                                    'input': [
                                        {
                                            'type': 'message',
                                            'role': 'user',
                                            'content': [{'type': 'input_text', 'text': payload['input']}],
                                        }
                                    ],
                                },
                            }
                        )
                    elif event_type == 'response.created':
                        response_id = event['response']['id']
                    elif event_type == 'response.output_audio.delta' and response_id:
                        if event.get('response_id') == response_id:
                            pcm.extend(base64.b64decode(event['delta'], validate=True))
                    elif event_type == 'response.done' and response_id:
                        response = event['response']
                        if response['id'] != response_id:
                            continue
                        if response['status'] != 'completed':
                            raise HTTPException(502, 'OpenAI Realtime speech generation did not complete.')
                        if not pcm or len(pcm) % 2:
                            raise HTTPException(502, 'OpenAI Realtime returned empty or invalid PCM audio.')
                        break
                else:
                    raise HTTPException(502, 'OpenAI Realtime closed before speech generation completed.')
    except TimeoutError:
        raise HTTPException(504, 'OpenAI Realtime speech synthesis timed out.') from None
    except aiohttp.WSServerHandshakeError as exc:
        raise HTTPException(502, f'OpenAI Realtime connection rejected (HTTP {exc.status}).') from None
    except aiohttp.ClientError:
        raise HTTPException(502, 'Could not connect to OpenAI Realtime.') from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(502, 'OpenAI Realtime returned invalid audio or event data.') from None

    audio = io.BytesIO()
    with wave.open(audio, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm)

    # Publish only complete files; simultaneous requests may synthesize the same cache key.
    temporary_path = file_path.with_name(f'{file_path.name}.{uuid.uuid4().hex}.tmp')
    try:
        async with aiofiles.open(temporary_path, 'wb') as f:
            await f.write(audio.getvalue())
        os.replace(temporary_path, file_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return FileResponse(file_path, media_type='audio/wav')


async def _tts_elevenlabs(request, payload, file_path, file_body_path, user):
    """Generate speech via the ElevenLabs TTS API."""
    voice_id = (payload.get('voice') or '').strip()
    if not voice_id:
        raise HTTPException(status_code=400, detail='Invalid voice id')

    available_voices = await get_available_voices(request)
    if available_voices and voice_id not in available_voices:
        raise HTTPException(status_code=400, detail='Invalid voice id')

    r = None
    try:
        session = await get_session()
        async with session.post(
            f'{ELEVENLABS_API_BASE_URL}/v1/text-to-speech/{voice_id}',
            json={
                'text': payload['input'],
                'model_id': await Config.get('audio.tts.model'),
                'voice_settings': {'stability': 0.5, 'similarity_boost': 0.5},
            },
            headers={
                'Accept': 'audio/mpeg',
                'Content-Type': 'application/json',
                'xi-api-key': await Config.get('audio.tts.api_key'),
            },
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        ) as r:
            r.raise_for_status()
            content_type = r.headers.get('Content-Type', 'audio/mpeg')
            await _write_tts_cache(file_path, await r.read(), file_body_path, payload, content_type)
        return FileResponse(file_path, media_type=content_type if USE_SLIM else None)
    except Exception as exc:
        log.exception(exc)
        await _raise_tts_error(exc, r)


async def _tts_azure(request, payload, file_path, file_body_path, user):
    """Generate speech via Azure Cognitive Services TTS."""
    az_region = await Config.get('audio.tts.azure.speech_region') or 'eastus'
    az_base = await Config.get('audio.tts.azure.speech_base_url')
    language = payload.get('voice') or await Config.get('audio.tts.voice')
    locale = '-'.join(language.split('-')[:2])
    output_format = await Config.get('audio.tts.azure.speech_output_format')

    ssml = (
        f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{html.escape(locale)}">'
        f'<voice name="{html.escape(language)}">{html.escape(payload["input"])}</voice>'
        f'</speak>'
    )

    r = None
    try:
        session = await get_session()
        async with session.post(
            (az_base or f'https://{az_region}.tts.speech.microsoft.com') + '/cognitiveservices/v1',
            headers={
                'Ocp-Apim-Subscription-Key': await Config.get('audio.tts.api_key'),
                'Content-Type': 'application/ssml+xml',
                'X-Microsoft-OutputFormat': output_format,
            },
            data=ssml,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        ) as r:
            r.raise_for_status()
            content_type = r.headers.get('Content-Type', 'audio/mpeg')
            await _write_tts_cache(file_path, await r.read(), file_body_path, payload, content_type)
        return FileResponse(file_path, media_type=content_type if USE_SLIM else None)
    except Exception as exc:
        log.exception(exc)
        await _raise_tts_error(exc, r)


async def _tts_transformers(request, payload, file_path, file_body_path, user):
    """Generate speech via the local HuggingFace SpeechT5 pipeline (thread-offloaded)."""
    if USE_SLIM:
        raise HTTPException(503, 'Configure an external text-to-speech engine. Local TTS is unavailable in slim.')
    import soundfile as sf
    import torch

    await asyncio.to_thread(load_speech_pipeline, request)

    embeddings = request.app.state.speech_speaker_embeddings_dataset
    model_name = await Config.get('audio.tts.model')

    idx = 6799
    try:
        idx = embeddings['filename'].index(model_name)
    except (ValueError, KeyError):
        log.debug('Speaker embedding not found for %s, using default index %s', model_name, idx)

    def _run_pipeline():
        speaker_embedding = torch.tensor(embeddings[idx]['xvector']).unsqueeze(0)
        wav = request.app.state.speech_synthesiser(
            payload['input'],  # raw text to synthesize
            forward_params={
                'speaker_embeddings': speaker_embedding,
            },
        )
        sf.write(str(file_path), wav['audio'], samplerate=wav['sampling_rate'])

    await asyncio.to_thread(_run_pipeline)

    # Audio file already written by sf.write; just persist the request metadata.
    async with aiofiles.open(file_body_path, 'w') as f:
        await f.write(JSONCodec.dumps(payload))
    return FileResponse(file_path)


async def _tts_mistral(request, payload, file_path, file_body_path, user):
    """Generate speech via the Mistral TTS API."""
    api_key = await Config.get('audio.tts.mistral.api_key')
    api_base_url = await Config.get('audio.tts.mistral.api_base_url') or 'https://api.mistral.ai/v1'

    if not api_key:
        raise HTTPException(status_code=400, detail='Mistral API key is required for Mistral TTS')

    r = None
    try:
        session = await get_session()
        r = await session.post(
            url=f'{api_base_url}/audio/speech',
            json={
                'input': payload.get('input', ''),  # text to synthesize
                'model': await Config.get('audio.tts.model') or 'voxtral-mini-tts-2603',
                'voice_id': payload.get('voice', ''),
                'response_format': 'mp3',
            },
            headers={
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        )
        r.raise_for_status()

        res = await r.json()
        audio_b64 = res.get('audio_data', '')
        if not audio_b64:
            raise ValueError('No audio_data in Mistral TTS response')

        await _write_tts_cache(file_path, base64.b64decode(audio_b64), file_body_path, payload)
        return FileResponse(file_path)
    except Exception as exc:
        log.exception(exc)
        await _raise_tts_error(exc, r)


# Dispatcher map: engine name -> handler
_TTS_ENGINES = {
    'openai': _tts_openai,
    'openai-realtime': _tts_openai_realtime,
    'elevenlabs': _tts_elevenlabs,
    'azure': _tts_azure,
    'transformers': _tts_transformers,
    'mistral': _tts_mistral,
}


@router.post('/speech')
async def speech(request: Request, user=Depends(get_verified_user)):
    engine = await Config.get('audio.tts.engine')
    if USE_SLIM and engine in ('', 'transformers'):
        raise HTTPException(503, 'Configure an external text-to-speech engine.')
    if engine == '':
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if user.role != 'admin' and not await has_permission(user.id, 'chat.tts', await Config.get('user.permissions')):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    body = await request.body()
    payload = None
    if engine == 'openai-realtime':
        try:
            payload = JSONCodec.loads(body)
        except (ValueError, TypeError):
            raise HTTPException(400, 'Invalid JSON payload') from None
        if not isinstance(payload, dict):
            raise HTTPException(400, 'Speech payload must be an object.')
        text = payload.get('input')
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, 'Speech input must be nonempty text.')
        model = await Config.get('audio.tts.model')
        voice = payload.get('voice') or await Config.get('audio.tts.voice')
        base_url = await Config.get('audio.tts.openai.api_base_url')
        if not all(isinstance(value, str) and value.strip() for value in (model, voice, base_url)):
            raise HTTPException(400, 'Configure the OpenAI Realtime model, voice, and API base URL.')
        base_url = base_url.strip().rstrip('/')
        try:
            url = urlsplit(base_url)
            valid = (
                url.scheme in ('http', 'https')
                and url.hostname
                and not (url.username or url.password or url.query or url.fragment)
            )
            url.port  # Validate a configured port before connecting.
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(400, 'OpenAI Realtime requires an HTTP(S) API base URL without credentials or a query.')
        payload = {'input': text, 'model': model.strip(), 'voice': voice.strip(), 'api_base_url': base_url}
        payload['instructions'] = (
            await Config.get('audio.tts.realtime.prompt_template') or DEFAULT_REALTIME_TTS_PROMPT_TEMPLATE
        )
        name = hashlib.sha256(JSONCodec.dumps({'engine': engine, **payload}).encode('utf-8')).hexdigest()
    else:
        name = hashlib.sha256(
            body
            + str(engine).encode('utf-8')
            + str(await Config.get('audio.tts.model')).encode('utf-8')
            + (b':slim' if USE_SLIM else b'')
        ).hexdigest()

    extension = 'wav' if engine == 'openai-realtime' else 'mp3'
    file_path = SPEECH_CACHE_DIR.joinpath(f'{name}.{extension}')
    file_body_path = SPEECH_CACHE_DIR.joinpath(f'{name}.json')

    # Return cached result if available
    if file_path.is_file():
        await publish_event(
            request,
            EVENTS.AUDIO_SPEECH_REQUESTED,
            actor=user,
            subject_id=name,
            data={'engine': engine, 'cached': True},
        )
        content_type = 'audio/wav' if engine == 'openai-realtime' else None
        if USE_SLIM and engine != 'openai-realtime':
            async with aiofiles.open(file_path.with_suffix('.mime')) as f:
                content_type = await f.read()
        return FileResponse(file_path, media_type=content_type)

    if payload is None:
        try:
            payload = JSONCodec.loads(body)
        except Exception as exc:
            log.exception(exc)
            raise HTTPException(status_code=400, detail='Invalid JSON payload')

    handler = _TTS_ENGINES.get(engine)
    if handler is None:
        raise HTTPException(status_code=400, detail=f'Unsupported TTS engine: {engine}')

    response = await handler(request, payload, file_path, file_body_path, user)
    await publish_event(
        request,
        EVENTS.AUDIO_SPEECH_REQUESTED,
        actor=user,
        subject_id=name,
        data={
            'engine': engine,
            'model': payload.get('model'),
            **({'input_preview': str(payload.get('input', ''))[:300]} if engine != 'openai-realtime' else {}),
            'cached': False,
        },
    )
    return response
