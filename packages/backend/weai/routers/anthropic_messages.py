"""Anthropic Messages API compatible routes and passthrough."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response, StreamingResponse

from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL
from weai.events.bus import publish_model_provider_request_failed
from weai.models.models import Models
from weai.providers.anthropic_proxy import count_anthropic_tokens, get_anthropic_request_target
from weai.providers.openai_connections import _clean_proxy_headers, get_all_models, get_openai_connection
from weai.routers.chat_completions import chat_completion
from weai.utils.anthropic import (
    convert_anthropic_payload_to_chat_completions,
    convert_chat_completions_response_to_anthropic,
    convert_chat_completions_stream_to_anthropic,
    is_anthropic_messages_passthrough,
)
from weai.utils.auth import get_verified_user
from weai.utils.session_pool import cleanup_response, get_client_timeout, get_session, stream_wrapper

log = logging.getLogger(__name__)

router = APIRouter()


@router.post('/api/message/count_tokens')
@router.post('/api/v1/messages/count_tokens')  # Anthropic Messages token-count endpoint
async def count_message_tokens(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    return {'input_tokens': await count_anthropic_tokens(request, form_data, user)}


async def passthrough_anthropic_messages(request: Request, form_data: dict, user) -> Response | dict:
    requested_model, payload, url, key, headers, cookies = await get_anthropic_request_target(
        request, form_data, user
    )
    request_url = f'{url.rstrip("/")}/messages'
    streaming_requested = bool(payload.get('stream'))
    from weai.agent_runtime.gateway import ProviderGateway

    provider_gateway = ProviderGateway()
    capability_overrides = getattr(request.state, 'resource_model_capabilities', None)
    prepared_request = provider_gateway.prepare(payload, url, capability_overrides)
    await provider_gateway.checkpoint(request, prepared_request)
    payload = prepared_request.payload
    payload_metrics = prepared_request.metrics
    log.info(
        'Anthropic provider request size: model=%s messages=%d serialized_chars=%d',
        requested_model,
        payload_metrics['message_count'],
        payload_metrics['serialized_chars'],
    )
    response = None
    streaming = False

    try:
        session = await get_session()
        response = await provider_gateway.send(
            session,
            'POST',
            request_url,
            prepared_request,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=streaming_requested),
            provider_base_url=url,
            capability_overrides=capability_overrides,
        )

        if 'text/event-stream' in response.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(response),
                status_code=response.status,
                headers=_clean_proxy_headers(response.headers),
            )

        try:
            response_data = await response.json()
        except Exception:
            response_data = await response.text()

        if response.status >= 400:
            await publish_model_provider_request_failed(
                request,
                actor=user,
                provider='openai-compatible',
                base_url=url,
                api_key=key,
                status=response.status,
                requested_model=requested_model,
                upstream_error=response_data,
            )
            retry_headers = {
                k: v for k, v in response.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')
            }
            if isinstance(response_data, (dict, list)):
                return JSONResponse(status_code=response.status, content=response_data, headers=retry_headers)
            return Response(status_code=response.status, content=response_data, headers=retry_headers)

        return response_data
    except HTTPException:
        raise
    except Exception:
        log.exception('Failed to passthrough Anthropic Messages request for model %s', requested_model)
        raise HTTPException(status_code=502, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)
    finally:
        if not streaming:
            await cleanup_response(response)


@router.post('/api/message')
@router.post('/api/v1/messages')  # Anthropic Messages API compatible endpoint
async def generate_messages(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    """Anthropic Messages API compatible endpoint."""
    requested_model = form_data.get('model', '')
    request.state.model_id = requested_model
    input_tokens = None
    try:
        input_tokens = await count_anthropic_tokens(request, form_data, user)
    except Exception:
        log.warning('Unable to count Anthropic input tokens for model %s', requested_model, exc_info=True)

    model_id = requested_model
    model_info = await Models.get_model_by_id(model_id)
    if model_info and model_info.base_model_id:
        model_id = model_info.base_model_id

    passthrough_params = []
    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS
    model = models.get(model_id)
    if model:
        url, _, api_config = await get_openai_connection(model['urlIdx'])
        if is_anthropic_messages_passthrough(url, api_config):
            return await passthrough_anthropic_messages(request, form_data, user)
        passthrough_params = api_config.get('passthrough_params') or []

    openai_payload = convert_anthropic_payload_to_chat_completions(form_data, passthrough_params)
    response = await chat_completion(request, openai_payload, user)

    if isinstance(response, StreamingResponse):
        return StreamingResponse(
            convert_chat_completions_stream_to_anthropic(
                response.body_iterator, model=requested_model, input_tokens=input_tokens
            ),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
            },
        )
    elif isinstance(response, dict):
        return convert_chat_completions_response_to_anthropic(
            response, model=requested_model, input_tokens=input_tokens
        )
    else:
        return response
