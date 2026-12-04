import asyncio
import copy
import logging
import sys

from fastapi import Request
from weai.config import (
    BYPASS_ADMIN_ACCESS_CONTROL,
    DEFAULT_ARENA_MODEL,
)
from weai.env import BYPASS_MODEL_ACCESS_CONTROL, GLOBAL_LOG_LEVEL, REDIS_KEY_PREFIX
from weai.models.access_grants import AccessGrants
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.models import Models
from weai.models.users import UserModel
from weai.providers import openai_connections
from weai.socket.utils import RedisDict
from weai.utils.access_control import has_access, has_base_model_access
from weai.utils.chat_variables import get_chat_variables_schema
from weai.utils.json_codec import JSONCodec
from weai.utils.model_ids import is_text_generation_model

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)

BASE_MODELS_CACHE_KEY = f'{REDIS_KEY_PREFIX}:models:base'


def public_model_params(params):
    controls = params.get('model_controls', {})
    public = (
        {
            'model_controls': {
                key: {
                    **{
                        field: control[field]
                        for field in ('label', 'description', 'default', 'display')
                        if field in control
                    },
                    'options': {key: {'label': option['label']} for key, option in control['options'].items()},
                }
                for key, control in controls.items()
            }
        }
        if controls
        else {}
    )
    if 'compact_token_threshold' in params:
        public['compact_token_threshold'] = params['compact_token_threshold']
    return public


async def fetch_openai_models(request: Request, user: UserModel = None):
    openai_response = await openai_connections.get_all_models(request, user=user)
    return openai_response['data']


async def get_all_base_models(request: Request, user: UserModel = None):
    config = await Config.get_many('openai.enable')
    if not config.get('openai.enable'):
        return []
    return await fetch_openai_models(request, user)


async def get_all_models(request, refresh: bool = False, user: UserModel = None):
    config = await Config.get_many(
        'models.base_models_cache',
        'evaluation.arena.enable',
        'evaluation.arena.models',
        'models.default_metadata',
        'models.default_params',
    )
    if refresh:
        await openai_connections.get_all_models.cache.clear()
        redis = getattr(request.app.state, 'redis', None)
        if redis is not None:
            await redis.delete(BASE_MODELS_CACHE_KEY)
        request.app.state.BASE_MODELS = []

    redis = getattr(request.app.state, 'redis', None)
    use_cache = config.get('models.base_models_cache') and not refresh
    base_models = None

    if use_cache and redis is not None:
        cached_base_models = await redis.get(BASE_MODELS_CACHE_KEY)
        if cached_base_models:
            base_models = JSONCodec.loads(cached_base_models)
            request.app.state.BASE_MODELS = base_models
        else:
            await openai_connections.get_all_models.cache.clear()
    elif use_cache and request.app.state.MODELS and request.app.state.BASE_MODELS:
        base_models = request.app.state.BASE_MODELS

    if base_models is None:
        base_models = await get_all_base_models(request, user=user)
        if base_models:
            request.app.state.BASE_MODELS = base_models
            if config.get('models.base_models_cache') and redis is not None:
                await redis.set(BASE_MODELS_CACHE_KEY, JSONCodec.dumps(base_models))
        else:
            base_models = request.app.state.BASE_MODELS

    # deep copy the base models to avoid modifying the original list
    models = [
        model.copy()
        for model in base_models
        if is_text_generation_model(
            model,
            allow_manual_override=bool(
                isinstance(model, dict) and (model.get('manual_model_id') or 'pipe' in model)
            ),
        )
    ]

    # If there are no models, return an empty list
    if len(models) == 0:
        return []

    # Add arena models
    if config.get('evaluation.arena.enable'):
        arena_models = []
        arena_config = config.get('evaluation.arena.models') or []
        if len(arena_config) > 0:
            arena_models = [
                {
                    'id': model['id'],
                    'name': model['name'],
                    'info': {
                        'meta': model['meta'],
                    },
                    'object': 'model',
                    'created': 0,
                    'owned_by': 'arena',
                    'arena': True,
                }
                for model in arena_config
            ]
        else:
            # Add default arena model
            arena_models = [
                {
                    'id': DEFAULT_ARENA_MODEL['id'],
                    'name': DEFAULT_ARENA_MODEL['name'],
                    'info': {
                        'meta': DEFAULT_ARENA_MODEL['meta'],
                    },
                    'object': 'model',
                    'created': 0,
                    'owned_by': 'arena',
                    'arena': True,
                }
            ]
        models = models + arena_models

    custom_models = await Models.get_all_models()

    base_model_lookup = {model['id']: model for model in models}

    existing_ids = {m['id'] for m in models}

    for custom_model in custom_models:
        if custom_model.base_model_id is None:
            # Override applied directly to a base model (shares the same ID)
            model = base_model_lookup.get(custom_model.id)

            if model:
                if custom_model.is_active:
                    arena_meta = model['info']['meta'] if model.get('arena') else None
                    model['name'] = custom_model.name
                    model['info'] = custom_model.model_dump()
                    if arena_meta:
                        # Evaluation config owns arena access grants and model_ids
                        model['info']['meta'].update(
                            {
                                key: arena_meta[key]
                                for key in ('access_grants', 'model_ids', 'filter_mode')
                                if key in arena_meta
                            }
                        )
                    schema = get_chat_variables_schema(custom_model.params.model_dump().get('system'))
                    if schema:
                        model['info'].setdefault('meta', {})['chat_variables_schema'] = schema
                    elif isinstance(model['info'].get('meta'), dict):
                        model['info']['meta'].pop('chat_variables_schema', None)

                    if 'info' in model:
                        model['info']['params'] = public_model_params(model['info'].get('params', {}))

                    model['actions'] = []
                    model['filters'] = []
                else:
                    models = [m for m in models if m is not model]

        elif custom_model.is_active:
            if custom_model.id in existing_ids:
                continue

            owned_by = 'openai'
            connection_type = None
            pipe = None

            base_model = base_model_lookup.get(custom_model.base_model_id)
            if base_model is None:
                base_model = base_model_lookup.get(custom_model.base_model_id.split(':')[0])
            if base_model:
                owned_by = base_model.get('owned_by', 'unknown')
                if 'pipe' in base_model:
                    pipe = base_model['pipe']
                connection_type = base_model.get('connection_type', None)

            model = {
                'id': f'{custom_model.id}',
                'name': custom_model.name,
                'object': 'model',
                'created': custom_model.created_at,
                'owned_by': owned_by,
                'connection_type': connection_type,
                'preset': True,
                **({'pipe': pipe} if pipe is not None else {}),
                **({'provider': base_model.get('provider')} if base_model and base_model.get('provider') else {}),
                **({'loaded': base_model.get('loaded')} if base_model and base_model.get('loaded') is not None else {}),
            }

            info = custom_model.model_dump()
            schema = get_chat_variables_schema(custom_model.params.model_dump().get('system'))
            if schema:
                info.setdefault('meta', {})['chat_variables_schema'] = schema
            elif isinstance(info.get('meta'), dict):
                info['meta'].pop('chat_variables_schema', None)
            info['params'] = public_model_params(info.get('params', {}))

            model['info'] = info
            model['actions'] = []
            model['filters'] = []

            models.append(model)

    # Apply global model defaults to all models
    # Per-model overrides take precedence over global defaults
    default_metadata = config.get('models.default_metadata') or {}

    if default_metadata:
        for model in models:
            info = model.get('info')

            if info is None:
                model['info'] = {'meta': copy.deepcopy(default_metadata)}
                continue

            meta = info.setdefault('meta', {})
            for key, value in default_metadata.items():
                if key == 'capabilities':
                    # Merge capabilities: defaults as base, per-model overrides win
                    existing = meta.get('capabilities') or {}
                    meta['capabilities'] = {**value, **existing}
                elif meta.get(key) is None:
                    meta[key] = copy.deepcopy(value)

    default_threshold = (config.get('models.default_params') or {}).get('compact_token_threshold')

    for model in models:
        if default_threshold is not None:
            info = model.get('info') or {}
            model['info'] = {
                **info,
                'params': {'compact_token_threshold': default_threshold, **(info.get('params') or {})},
            }
        model.pop('action_ids', None)
        model.pop('filter_ids', None)
        model['actions'] = []
        model['filters'] = []

    log.debug('get_all_models() returned %s models', len(models))

    models_dict = {}
    for model in models:
        model = model.copy()
        models_dict[model['id']] = model
    if isinstance(request.app.state.MODELS, RedisDict):
        try:
            request.app.state.MODELS.set(models_dict)
        except Exception as e:
            log.warning(f'Failed to update Redis model cache, using in-process cache: {e}')
            request.app.state.MODELS = models_dict
    else:
        request.app.state.MODELS = models_dict

    return models


async def check_model_access(user, model, model_info=None, db=None):
    if model.get('arena'):
        meta = model.get('info', {}).get('meta', {})
        access_grants = meta.get('access_grants', [])
        if not (
            (not access_grants and user.role == 'admin')
            or await has_access(
                user.id,
                permission='read',
                access_grants=access_grants,
                db=db,
            )
        ):
            log.warning(
                'Model access denied: user_id=%r model_id=%r reason=arena_read_denied',
                user.id,
                model.get('id'),
            )
            raise Exception('Model not found')
    else:
        # Callers that already fetched the row (chat completion entry) pass it in
        if model_info is None or model_info.id != model.get('id'):
            model_info = await Models.get_model_by_id(model.get('id'), db=db)
        if not model_info:
            log.warning(
                'Model access denied: user_id=%r model_id=%r reason=model_unregistered',
                user.id,
                model.get('id'),
            )
            raise Exception('Model not found')

        # One group-membership fetch shared by the direct check and every
        # base-model hop; skipped when no check below needs it.
        user_group_ids = None
        if user.id != model_info.user_id or model_info.base_model_id:
            user_group_ids = {
                group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)
            }

        if not (
            user.id == model_info.user_id
            or await AccessGrants.has_access(
                user_id=user.id,
                resource_type='model',
                resource_id=model_info.id,
                permission='read',
                user_group_ids=user_group_ids,
                db=db,
            )
        ):
            log.warning(
                'Model access denied: user_id=%r model_id=%r reason=model_read_denied',
                user.id,
                model_info.id,
            )
            raise Exception('Model not found')

        # Enforce access on chained base models
        if not await has_base_model_access(
            user.id, model_info, user_role=user.role, user_group_ids=user_group_ids, db=db
        ):
            raise Exception('Model not found')


async def get_filtered_models(models, user, db=None):
    # Filter out models that the user does not have access to
    if (
        user.role == 'user' or (user.role == 'admin' and not BYPASS_ADMIN_ACCESS_CONTROL)
    ) and not BYPASS_MODEL_ACCESS_CONTROL:
        model_infos = {}
        for model in models:
            if model.get('arena'):
                continue
            info = model.get('info')
            if info:
                model_infos[model['id']] = info

        user_group_ids = {
            group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)
        }

        # Batch-fetch accessible resource IDs in a single query instead of N has_access calls
        accessible_model_ids = await AccessGrants.get_accessible_resource_ids(
            user_id=user.id,
            resource_type='model',
            resource_ids=list(model_infos.keys()),
            permission='read',
            user_group_ids=user_group_ids,
            db=db,
        )

        filtered_models = []
        for model in models:
            if model.get('arena'):
                meta = model.get('info', {}).get('meta', {})
                access_grants = meta.get('access_grants', [])
                if (not access_grants and user.role == 'admin') or await has_access(
                    user.id,
                    permission='read',
                    access_grants=access_grants,
                    user_group_ids=user_group_ids,
                ):
                    filtered_models.append(model)
                continue

            model_info = model_infos.get(model['id'])
            if model_info:
                if (
                    (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL)
                    or user.id == model_info.get('user_id')
                    or model['id'] in accessible_model_ids
                ):
                    filtered_models.append(model)
            elif user.role == 'admin':
                # No DB entry means no access control configured yet;
                # only admins can see unconfigured models.
                filtered_models.append(model)

        return filtered_models
    else:
        return models
