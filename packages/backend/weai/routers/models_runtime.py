"""Runtime model listing, model unloading, and embeddings routes."""

from __future__ import annotations

import logging

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from weai.env import AIOHTTP_CLIENT_SESSION_SSL
from weai.model_routing.tier_service import virtual_catalog
from weai.models.config import Config
from weai.models.models import Models, normalize_model_tags
from weai.providers.openai_connections import clear_models_cache
from weai.utils.auth import get_admin_user, get_verified_user
from weai.utils.embeddings import generate_embeddings
from weai.utils.headers import get_headers_and_cookies
from weai.utils.json_codec import JSONCodec
from weai.utils.model_ids import strip_provider_model_prefix
from weai.utils.models import get_all_base_models, get_all_models, get_filtered_models

log = logging.getLogger(__name__)

router = APIRouter()


@router.get('/api/models')
@router.get('/api/v1/models')  # Experimental: Compatibility with OpenAI API
async def get_models(request: Request, refresh: bool = False, user=Depends(get_verified_user)):
    if user.role != 'admin':
        return {'data': await virtual_catalog(user)}
    all_models = await get_all_models(request, refresh=refresh, user=user)

    # Keep filter pipelines off the model menu; they work backstage.
    models = [
        model for model in all_models if not ('pipeline' in model and model['pipeline'].get('type', None) == 'filter')
    ]

    # Chat requests resolve models by ID from request.app.state.MODELS, where
    # duplicate IDs collapse to the last model. Return the same effective list.
    models = list({model['id']: model for model in models}.values())

    # Access-filter first so the per-model payload work below only runs for
    # models the caller can actually see.
    models = await get_filtered_models(models, user)

    for model in models:
        info = model.get('info') if isinstance(model.get('info'), dict) else {}
        meta = info.get('meta') if isinstance(info.get('meta'), dict) else {}

        # Leave profile images out; this model list is traveling light.
        meta.pop('profile_image_url', None)

        if 'tags' in meta:
            meta['tags'] = normalize_model_tags(meta['tags'])

        tags = normalize_model_tags(meta.get('tags')) + normalize_model_tags(model.get('tags'))
        model['tags'] = list({tag['name']: tag for tag in tags}.values())

    model_order_list = await Config.get('ui.model_order_list')
    if model_order_list:
        model_order_dict = {model_id: i for i, model_id in enumerate(model_order_list)}
        # Configured models get the front seats; the rest line up by name.
        models.sort(
            key=lambda model: (
                model_order_dict.get(model.get('id', ''), float('inf')),
                (model.get('name', '') or ''),
            )
        )

    tier_models = await virtual_catalog(user)
    tier_ids = {model['id'] for model in tier_models}
    models = [*tier_models, *[model for model in models if model.get('id') not in tier_ids]]

    if log.isEnabledFor(logging.DEBUG):
        log.debug(
            f'/api/models returned filtered models accessible to the user: {JSONCodec.dumps([model.get("id") for model in models])}'
        )
    return {'data': models}


@router.get('/api/models/base')
async def get_base_models(request: Request, user=Depends(get_admin_user)):
    models = await get_all_base_models(request, user=user)
    return {'data': models}


class ModelUnloadForm(BaseModel):
    model: str


@router.post('/api/models/unload')
async def unload_model(request: Request, form_data: ModelUnloadForm, user=Depends(get_admin_user)):
    """
    Unified model unload endpoint.
    Resolves the provider that owns the model and calls its native unload mechanism.
    Supports providers that expose a native model-unload API.
    """
    model_id = form_data.model
    openai_models = getattr(request.app.state, 'OPENAI_MODELS', None) or {}

    seen = set()
    while model_id not in openai_models and model_id not in seen:
        seen.add(model_id)
        model_info = await Models.get_model_by_id(model_id)
        if not model_info or not model_info.base_model_id:
            break
        model_id = model_info.base_model_id

    if model_id in openai_models:
        openai_config = await Config.get_many('openai.api_configs', 'openai.api_base_urls', 'openai.api_keys')
        openai_api_configs = openai_config.get('openai.api_configs') or {}
        openai_base_urls = openai_config.get('openai.api_base_urls') or []
        openai_api_keys = openai_config.get('openai.api_keys') or []
        model_info = openai_models[model_id]
        idx = model_info.get('urlIdx')
        api_config = openai_api_configs.get(str(idx), {})
        provider = api_config.get('provider', '')
        base_url = openai_base_urls[idx]
        key = openai_api_keys[idx] if idx < len(openai_api_keys) else ''

        if provider == 'llama.cpp':
            root_url = base_url.rstrip('/').removesuffix('/v1')
            actual_model = strip_provider_model_prefix(model_id, api_config.get('prefix_id'))
            try:
                timeout = aiohttp.ClientTimeout(total=30)
                async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                    headers, cookies = await get_headers_and_cookies(request, base_url, key, api_config, user=user)
                    async with session.post(
                        f'{root_url}/models/unload',
                        json={'model': actual_model},
                        headers=headers,
                        cookies=cookies,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if not r.ok:
                            detail = await r.text()
                            raise HTTPException(status_code=r.status, detail=detail)
                        result = await r.json()
            except HTTPException:
                raise
            except Exception as e:
                log.exception(f'Failed to unload model via llama.cpp: {e}')
                raise HTTPException(status_code=500, detail=str(e))
            await clear_models_cache(request)
            return result
        raise HTTPException(
            status_code=400,
            detail=f'Provider "{provider or "default"}" does not support model unloading',
        )

    raise HTTPException(status_code=404, detail=f'Model "{model_id}" not found')


@router.post('/api/embeddings')
@router.post('/api/v1/embeddings')  # Experimental: Compatibility with OpenAI API
async def embeddings(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """OpenAI-compatible embeddings endpoint."""
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)
    return await generate_embeddings(request, form_data, user)
