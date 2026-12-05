from __future__ import annotations

import logging

from fastapi import HTTPException, Request

from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL, BYPASS_MODEL_ACCESS_CONTROL
from weai.events.bus import publish_model_provider_request_failed
from weai.models.models import Models
from weai.models.users import UserModel
from weai.providers.openai_connections import (
    _read_provider_response,
    get_all_models,
    get_openai_connection,
)
from weai.utils.access_control import check_model_access
from weai.utils.anthropic import ANTHROPIC_VERSION, is_anthropic_url
from weai.utils.headers import get_headers_and_cookies
from weai.utils.model_ids import strip_provider_model_prefix
from weai.utils.session_pool import cleanup_response, get_client_timeout, get_session

log = logging.getLogger(__name__)


async def get_anthropic_request_target(request: Request, form_data: dict, user: UserModel):
    """Resolve the upstream connection, payload and auth headers for a native Anthropic request."""
    requested_model = form_data.get('model')
    if not requested_model:
        raise HTTPException(status_code=400, detail='model is required')

    payload = {**form_data}
    model_id = requested_model
    model_info = await Models.get_model_by_id(model_id)
    await check_model_access(user, model_info, BYPASS_MODEL_ACCESS_CONTROL)

    if model_info and model_info.base_model_id:
        model_id = model_info.base_model_id
        payload['model'] = model_id

    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS

    model = models.get(model_id)
    if not model or 'urlIdx' not in model:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.MODEL_NOT_FOUND())

    url, key, api_config = await get_openai_connection(model['urlIdx'])
    prefix_id = api_config.get('prefix_id')
    payload['model'] = strip_provider_model_prefix(payload['model'], prefix_id)

    headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

    # Anthropic's native endpoints reject bearer auth, the key belongs in x-api-key.
    if is_anthropic_url(url):
        headers.setdefault('anthropic-version', ANTHROPIC_VERSION)
        if api_config.get('auth_type') in (None, 'bearer'):
            headers.pop('Authorization', None)
            headers.setdefault('x-api-key', key)

    return requested_model, payload, url, key, headers, cookies


async def count_anthropic_tokens(request: Request, form_data: dict, user: UserModel) -> int:
    """Forward an Anthropic token-count request through an OpenAI-compatible connection."""
    requested_model, payload, url, key, headers, cookies = await get_anthropic_request_target(request, form_data, user)
    request_url = f'{url.rstrip("/")}/messages/count_tokens'
    from weai.agent_runtime.gateway import ProviderGateway

    provider_gateway = ProviderGateway()
    prepared_request = provider_gateway.prepare(payload, url)
    await provider_gateway.checkpoint(request, prepared_request, metadata={})
    response = None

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
            timeout=get_client_timeout(),
            provider_base_url=url,
        )

        response_data = await _read_provider_response(response, request_url)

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
            raise HTTPException(status_code=response.status, detail=response_data)

        input_tokens = response_data.get('input_tokens') if isinstance(response_data, dict) else None
        if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
            raise HTTPException(status_code=502, detail='Invalid token-count response from upstream provider')

        return input_tokens
    except HTTPException:
        raise
    except Exception:
        log.exception('Failed to count Anthropic tokens for model %s', requested_model)
        raise HTTPException(status_code=502, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)
    finally:
        await cleanup_response(response)
