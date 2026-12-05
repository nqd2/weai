from __future__ import annotations

import logging
from typing import Optional

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL, BYPASS_MODEL_ACCESS_CONTROL
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.model_routing.tier_service import virtual_catalog
from weai.models.config import Config
from weai.providers.openai_connections import (
    _MODEL_LIST_TIMEOUT,
    clear_models_cache,
    get_all_models,
    get_filtered_models,
    get_model_management_connection,
    get_models_request,
    get_openai_connection,
    send_model_management_request,
)
from weai.utils.anthropic import get_anthropic_models, is_anthropic_url
from weai.utils.auth import get_admin_user, get_verified_user
from weai.utils.headers import get_headers_and_cookies
from weai.utils.json_codec import JSONCodec
from weai.utils.model_ids import is_text_generation_model, strip_provider_model_prefix

log = logging.getLogger(__name__)

router = APIRouter()


@router.get('/models')
@router.get('/models/{url_idx}')
async def get_models(request: Request, url_idx: int | None = None, user=Depends(get_verified_user)):
    if user.role != 'admin':
        if url_idx is not None:
            raise HTTPException(401, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
        return {'object': 'list', 'data': await virtual_catalog(user)}

    if not await Config.get('openai.enable'):
        raise HTTPException(status_code=503, detail='OpenAI API is disabled')

    models = {
        'data': [],
    }

    if url_idx is None:
        models = await get_all_models(request, user=user)
    else:
        url, key, api_config = await get_openai_connection(url_idx)

        r = None
        async with aiohttp.ClientSession(
            trust_env=True,
            timeout=_MODEL_LIST_TIMEOUT,
        ) as session:
            try:
                headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

                if api_config.get('azure') or api_config.get('provider') == 'azure':
                    models = {
                        'data': api_config.get('model_ids', []) or [],
                        'object': 'list',
                    }
                elif is_anthropic_url(url):
                    models = await get_anthropic_models(url, key, user=user)
                    if models is None:
                        raise Exception('Failed to connect to Anthropic API')
                else:
                    async with session.get(
                        f'{url}/models',
                        headers=headers,
                        cookies=cookies,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if r.status != 200:
                            error_detail = f'HTTP Error: {r.status}'
                            try:
                                res = await r.json(loads=JSONCodec.loads)
                                if 'error' in res:
                                    error_detail = f'External Error: {res["error"]}'
                            except Exception:
                                pass
                            raise Exception(error_detail)

                        response_data = await r.json(loads=JSONCodec.loads)

                        if isinstance(response_data, dict) and isinstance(response_data.get('data'), list):
                            response_data['data'] = [
                                model
                                for model in response_data['data']
                                if is_text_generation_model(model)
                            ]

                        models = response_data
            except aiohttp.ClientError as e:
                # ClientError covers all aiohttp requests issues
                log.exception(f'Client error: {str(e)}')
                raise HTTPException(status_code=500, detail='WeAI: Server Connection Error')
            except Exception as e:
                log.exception(f'Unexpected error: {e}')
                error_detail = f'Unexpected error: {str(e)}'
                raise HTTPException(status_code=500, detail=error_detail)

    if user.role == 'user' and not BYPASS_MODEL_ACCESS_CONTROL:
        models['data'] = await get_filtered_models(models, user)

    return models


class ProviderModelOperationForm(BaseModel):
    model: str
    model_config = ConfigDict(extra='allow')


@router.get('/models/{url_idx}/catalog')
async def get_provider_model_catalog(request: Request, url_idx: int, user=Depends(get_admin_user)):
    return await send_model_management_request(request, url_idx, 'list', user=user)


@router.post('/models/{url_idx}/download')
async def download_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    root_url, _, api_config, provider = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'download', 'POST', payload, user=user)
    await clear_models_cache(request)
    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_MODEL_CREATED,
        actor=user,
        subject_id=payload['model'],
        data={'provider': provider, 'url_idx': url_idx, 'base_url': root_url},
    )
    return result


@router.get('/models/{url_idx}/download/status/{job_id}')
async def get_provider_model_download_status(
    request: Request,
    url_idx: int,
    job_id: str,
    user=Depends(get_admin_user),
):
    return await send_model_management_request(
        request,
        url_idx,
        'download_status',
        path_params={'job_id': job_id},
        user=user,
    )


@router.post('/models/{url_idx}/load')
async def load_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    _, _, api_config, _ = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'load', 'POST', payload, user=user)
    await clear_models_cache(request)
    return result


@router.post('/models/{url_idx}/unload')
async def unload_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    _, _, api_config, _ = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'unload', 'POST', payload, user=user)
    await clear_models_cache(request)
    return result


@router.get('/models/{url_idx}/sse')
async def stream_provider_model_events(request: Request, url_idx: int, user=Depends(get_admin_user)):
    return await send_model_management_request(request, url_idx, 'sse', stream=True, user=user)


@router.delete('/models/{url_idx}')
async def delete_provider_model(
    request: Request,
    url_idx: int,
    model: str,
    user=Depends(get_admin_user),
):
    root_url, _, api_config, provider = await get_model_management_connection(url_idx)
    actual_model = strip_provider_model_prefix(model, api_config.get('prefix_id'))

    result = await send_model_management_request(
        request,
        url_idx,
        'delete',
        'DELETE',
        query={'model': actual_model},
        user=user,
    )
    await clear_models_cache(request)
    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_MODEL_DELETED,
        actor=user,
        subject_id=actual_model,
        data={'provider': provider, 'url_idx': url_idx, 'base_url': root_url},
    )
    return result
