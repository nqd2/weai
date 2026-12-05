from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from weai.env import AIOHTTP_CLIENT_SESSION_SSL, ENABLE_OPENAI_API_PASSTHROUGH
from weai.events.bus import publish_model_provider_request_failed
from weai.providers.openai_connections import (
    _clean_proxy_headers,
    _read_provider_response,
    get_all_models,
    get_openai_connection,
)
from weai.providers.openai_translators import convert_to_azure_payload
from weai.utils.auth import get_verified_user
from weai.utils.headers import get_headers_and_cookies
from weai.utils.json_codec import JSONCodec
from weai.utils.session_pool import cleanup_response, get_client_timeout, get_session, stream_wrapper

log = logging.getLogger(__name__)

router = APIRouter()


@router.api_route('/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE'])
async def proxy(path: str, request: Request, user=Depends(get_verified_user)):
    """
    Deprecated: proxy all requests to OpenAI API.
    Disabled by default. Set ENABLE_OPENAI_API_PASSTHROUGH=True to enable.
    """

    if user.role != 'admin' or not ENABLE_OPENAI_API_PASSTHROUGH:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Direct API passthrough is disabled. Set ENABLE_OPENAI_API_PASSTHROUGH=True to enable.',
        )

    body = await request.body()

    # Parse JSON body to resolve model-based routing
    payload = None
    if body:
        try:
            payload = JSONCodec.loads(body)
        except (JSONCodec.JSONDecodeError, ValueError):
            payload = None
    is_streaming_request = bool(payload.get('stream', False)) if isinstance(payload, dict) else False

    idx = 0
    model_id = payload.get('model') if isinstance(payload, dict) else None
    request.state.model_id = model_id
    if model_id:
        models = request.app.state.OPENAI_MODELS
        if not models or model_id not in models:
            await get_all_models(request, user=user)
            models = request.app.state.OPENAI_MODELS
        if model_id in models:
            idx = models[model_id]['urlIdx']

    url, key, api_config = await get_openai_connection(idx)
    base_url = url

    r = None
    streaming = False

    try:
        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

        if api_config.get('azure') or api_config.get('provider') == 'azure':
            # Only set api-key header if not using Azure Entra ID authentication
            auth_type = api_config.get('auth_type', 'bearer')
            if auth_type not in ('azure_ad', 'microsoft_entra_id'):
                headers['api-key'] = key

            is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

            if is_azure_v1:
                qs = request.url.query
                request_url = f'{url.rstrip("/")}/{path}' + (f'?{qs}' if qs else '')
            else:
                api_version = api_config.get('api_version', '2023-03-15-preview')
                headers['api-version'] = api_version

                payload = JSONCodec.loads(body)
                url, payload = convert_to_azure_payload(url, payload, api_version)
                body = JSONCodec.dumps(payload).encode()

                request_url = f'{url}/{path}?api-version={api_version}'
        else:
            request_url = f'{url}/{path}'

        # Prepare after provider-specific URL and payload transformations.
        try:
            validation_payload = JSONCodec.loads(body)
            is_json_body = True
        except Exception:
            validation_payload = None
            is_json_body = False
        prepared_request = None
        if isinstance(validation_payload, dict):
            from weai.agent_runtime.gateway import ProviderGateway

            provider_gateway = ProviderGateway()
            prepared_request = provider_gateway.prepare(validation_payload, base_url)
            await provider_gateway.checkpoint(request, prepared_request)
            body = prepared_request.wire_body.encode('utf-8')
            payload_metrics = prepared_request.metrics
            log.info(
                'Provider proxy request size: model=%s messages=%d serialized_chars=%d',
                prepared_request.payload.get('model'), payload_metrics['message_count'],
                payload_metrics['serialized_chars'],
            )
        elif body:
            content_types = [request.headers.get('content-type', '')]
            content_types.extend(value for key, value in headers.items() if key.lower() == 'content-type')
            media_types = [str(value).split(';', 1)[0].strip().lower() for value in content_types]
            if is_json_body or any(value == 'application/json' or value.endswith('+json') for value in media_types):
                # Non-object JSON and malformed bodies sent or declared as JSON
                # are unchanged, so check the exact bytes sent to the provider.
                from weai.agent_runtime.request_budget import RequestBudgetManager

                RequestBudgetManager().validate(body)

        session = await get_session()
        if prepared_request is not None:
            r = await provider_gateway.send(
                session,
                request.method,
                request_url,
                prepared_request,
                headers=headers,
                cookies=cookies,
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
                timeout=get_client_timeout(stream=is_streaming_request),
                provider_base_url=base_url,
            )
        else:
            r = await session.request(
                method=request.method,
                url=request_url,
                data=body,
                headers=headers,
                cookies=cookies,
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
                timeout=get_client_timeout(stream=is_streaming_request),
            )
        log.info(
            'Provider proxy response: status=%s request_id=%s',
            r.status, r.headers.get('x-request-id') or r.headers.get('request-id'),
        )

        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(r, passthrough=True),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            response_data = await _read_provider_response(r, request_url)

            if r.status >= 400:
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=base_url,
                    api_key=key,
                    status=r.status,
                    requested_model=model_id,
                    upstream_error=response_data,
                )
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response_data, headers=retry_headers)

            return response_data

    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=r.status if r else 500,
            detail='WeAI: Server Connection Error',
        )
    finally:
        if not streaming:
            await cleanup_response(r)
