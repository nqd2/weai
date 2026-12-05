"""Application config, version, changelog, usage, and health/readiness probes."""

from __future__ import annotations

import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from starlette.responses import Response

from weai.config.webui_chat import DEFAULT_LOCALE, ENABLE_ADMIN_ANALYTICS, ENABLE_ADMIN_EXPORT, IFRAME_CSP
import weai.config.paths_storage as paths_storage
from weai.env import ENABLE_ADMIN_CHAT_ACCESS, WEAI_AUTH
from weai.config.retrieval import GOOGLE_DRIVE_API_KEY, GOOGLE_DRIVE_APP_ID
from weai.config.auth_oauth import OAUTH_PROVIDERS
from weai.env import (
    DEPLOYMENT_ID,
    ENABLE_EASTER_EGGS,
    ENABLE_PLUGINS,
    ENABLE_PUBLIC_ACTIVE_USERS_COUNT,
    ENABLE_PYODIDE_FILE_PERSISTENCE,
    ENABLE_SIGNUP_PASSWORD_CONFIRMATION,
    ENABLE_TOOL_SERVERS,
    ENABLE_TOOLS,
    ENABLE_WEBSOCKET_SUPPORT,
    USE_SLIM,
    VERSION,
    WEAI_AUTH_TRUSTED_EMAIL_HEADER,
    WEBSOCKET_HEARTBEAT_INTERVAL,
)
from weai.internal.db import engine
from weai.model_routing.tier_service import is_tier_group, normalize_group_id
from weai.models.config import Config
from weai.models.groups import Groups, resolve_group_default_models
from weai.models.users import Users
from weai.releases.release_routes import local_changelog
from weai.routers.models_runtime import get_models
from weai.socket.sessions import get_models_in_use
from weai.utils.auth import decode_token, get_http_authorization_cred, get_verified_user, is_valid_token

log = logging.getLogger(__name__)

router = APIRouter()


@router.get('/api/config')
async def get_app_config(request: Request, response: Response):
    user = None
    token = None

    auth_header = request.headers.get('Authorization')
    if auth_header:
        cred = get_http_authorization_cred(auth_header)
        if cred:
            token = cred.credentials

    if not token and 'token' in request.cookies:
        token = request.cookies.get('token')

    if token:
        try:
            data = decode_token(token)
            if data is not None and 'id' in data and await is_valid_token(data, request.app.state.redis):
                user = await Users.get_user_by_id(data['id'])
        except Exception as e:
            log.debug(f'Invalid or expired token in /api/config: {e}')
            user = None
            if 'token' in request.cookies:
                response.delete_cookie('token')

    group_defaults = None
    if user is not None and user.role in ('admin', 'user'):
        group_defaults, _ = resolve_group_default_models(
            await Groups.get_groups_by_member_id(user.id, include_inherited=True)
        )
        if group_defaults:
            try:
                models = (await get_models(request, user=user))['data']
                available = {
                    model['id']
                    for model in models
                    if not ((model.get('info') or {}).get('meta') or {}).get('hidden', False)
                }
                group_defaults = [model_id for model_id in group_defaults if model_id in available]
            except Exception:
                log.exception('Unable to resolve available group default models')
                group_defaults = None

    onboarding = False
    if user is None:
        onboarding = not await Users.has_users()

    config = await Config.get_many(
        'oauth.enable',
        'oauth.auto_redirect',
        'ui.enable_signup',
        'ui.enable_login_form',
        'auth.enable_api_keys',
        'ui.enable_password_change_form',
        'direct.enable',
        'direct.integrations.enable',
        'folders.enable',
        'folders.max_file_count',
        'notifications.enable',
        'chat.context_compaction.enable',
        'chat.tool_permissions.enable',
        'web.search.enable',
        'web.search.confirmation.enable',
        'web.search.confirmation.content',
        'code_execution.enable',
        'code_interpreter.enable',
        'image_generation.enable',
        'task.autocomplete.enable',
        'task.title.enable',
        'task.follow_up.enable',
        'task.tags.enable',
        'ui.enable_message_rating',
        'users.enable_status',
        'google_drive.enable',
        'google_workspace.cli.enable',
        'oauth.google.client_id',
        'google_drive.app_id',
        'google_drive.api_key',
        'memories.enable',
        'ui.default_models',
        'ui.default_pinned_models',
        'ui.default_interface_settings',
        'ui.visibility',
        'ui.i18n',
        'ui.prompt_suggestions',
        'ui.prompt_suggestions_i18n',
        'code_execution.engine',
        'code_interpreter.engine',
        'rag.file.max_size',
        'rag.file.max_count',
        'file.image_compression_width',
        'file.image_compression_height',
        'user.permissions',
        'ui.pending_user_overlay_title',
        'ui.pending_user_overlay_content',
        'ui.watermark',
    )

    return {
        **({'onboarding': True} if onboarding else {}),
        'status': True,
        'name': getattr(request.app.state, 'WEAI_NAME', paths_storage.WEAI_NAME),
        'version': VERSION,
        'default_locale': str(DEFAULT_LOCALE),
        'google_drive': {
            'client_id': os.getenv('GOOGLE_WORKSPACE_CLIENT_ID') or config.get('oauth.google.client_id') or '',
            'api_key': config.get('google_drive.api_key') or GOOGLE_DRIVE_API_KEY,
            'app_id': config.get('google_drive.app_id') or GOOGLE_DRIVE_APP_ID,
        },
        'i18n': config.get('ui.i18n') or {},
        'oauth': {
            'providers': (
                {name: provider.get('name', name) for name, provider in OAUTH_PROVIDERS.items()}
                if config.get('oauth.enable', True)
                else {}
            ),
            'auto_redirect': config.get('oauth.auto_redirect'),
        },
        'features': {
            'slim': USE_SLIM,
            'auth': WEAI_AUTH,
            'auth_trusted_header': bool(WEAI_AUTH_TRUSTED_EMAIL_HEADER),
            'enable_signup_password_confirmation': ENABLE_SIGNUP_PASSWORD_CONFIRMATION,
            'enable_signup': onboarding and config.get('ui.enable_login_form'),
            'enable_login_form': config.get('ui.enable_login_form'),
            'enable_websocket': ENABLE_WEBSOCKET_SUPPORT,
            **(
                {'websocket_heartbeat_interval': WEBSOCKET_HEARTBEAT_INTERVAL}
                if WEBSOCKET_HEARTBEAT_INTERVAL is not None
                else {}
            ),
            **(
                {
                    'enable_api_keys': config.get('auth.enable_api_keys'),
                    'enable_password_change_form': config.get('ui.enable_password_change_form'),
                    'enable_version_update_check': False,
                    'enable_pyodide_file_persistence': ENABLE_PYODIDE_FILE_PERSISTENCE,
                    'enable_public_active_users_count': ENABLE_PUBLIC_ACTIVE_USERS_COUNT,
                    'enable_easter_eggs': ENABLE_EASTER_EGGS,
                    'enable_direct_connections': user.role == 'admin' and config.get('direct.enable'),
                    'enable_direct_integrations': ENABLE_TOOL_SERVERS
                    and config.get('direct.integrations.enable', False),
                    'enable_plugins': ENABLE_PLUGINS,
                    'enable_tools': ENABLE_TOOLS,
                    'enable_tool_servers': ENABLE_TOOL_SERVERS,
                    'enable_folders': config.get('folders.enable'),
                    'folder_max_file_count': config.get('folders.max_file_count'),
                    'enable_notifications': config.get('notifications.enable'),
                    'enable_context_compaction': config.get('chat.context_compaction.enable'),
                    'enable_tool_permissions': config.get('chat.tool_permissions.enable'),
                    'enable_web_search': config.get('web.search.enable'),
                    'enable_web_search_confirmation': config.get('web.search.confirmation.enable'),
                    'web_search_confirmation_content': config.get('web.search.confirmation.content'),
                    'enable_code_execution': config.get('code_execution.enable'),
                    'enable_code_interpreter': config.get('code_interpreter.enable'),
                    'enable_image_generation': config.get('image_generation.enable'),
                    'enable_autocomplete_generation': config.get('task.autocomplete.enable'),
                    'enable_title_generation': config.get('task.title.enable'),
                    'enable_follow_up_generation': config.get('task.follow_up.enable'),
                    'enable_tags_generation': config.get('task.tags.enable'),
                    'enable_message_rating': config.get('ui.enable_message_rating'),
                    'enable_user_status': config.get('users.enable_status'),
                    'enable_admin_export': ENABLE_ADMIN_EXPORT,
                    'enable_admin_chat_access': ENABLE_ADMIN_CHAT_ACCESS,
                    'enable_admin_analytics': ENABLE_ADMIN_ANALYTICS,
                    'enable_google_drive_integration': config.get('google_drive.enable'),
                    'google_workspace_cli_enabled': bool(config.get('google_workspace.cli.enable', False)),
                    'enable_memories': config.get('memories.enable'),
                }
                if user is not None
                else {}
            ),
        },
        **(
            {
                'default_models': (
                    ','.join(group_defaults) if group_defaults else config.get('ui.default_models')
                )
                if user.role == 'admin'
                else '',
                'default_pinned_models': config.get('ui.default_pinned_models') if user.role == 'admin' else '',
                'default_prompt_suggestions': config.get('ui.prompt_suggestions'),
                'default_prompt_suggestions_i18n': config.get('ui.prompt_suggestions_i18n'),
                'code': {
                    'engine': config.get('code_execution.engine'),
                    'interpreter_engine': config.get('code_interpreter.engine'),
                },
                'file': {
                    'max_size': config.get('rag.file.max_size'),
                    'max_count': config.get('rag.file.max_count'),
                    'image_compression': {
                        'width': config.get('file.image_compression_width'),
                        'height': config.get('file.image_compression_height'),
                    },
                },
                'permissions': {**(config.get('user.permissions') or {})},
                'ui': {
                    'default_interface_settings': config.get('ui.default_interface_settings'),
                    'visibility': config.get('ui.visibility'),
                    'pending_user_overlay_title': config.get('ui.pending_user_overlay_title'),
                    'pending_user_overlay_content': config.get('ui.pending_user_overlay_content'),
                    'response_watermark': config.get('ui.watermark'),
                    'iframe_csp': IFRAME_CSP,
                },
            }
            if user is not None and (user.role in ['admin', 'user'])
            else {
                **(
                    {
                        'ui': {
                            'pending_user_overlay_title': config.get('ui.pending_user_overlay_title'),
                            'pending_user_overlay_content': config.get('ui.pending_user_overlay_content'),
                        }
                    }
                    if user and user.role == 'pending'
                    else {}
                ),
            }
        ),
    }


@router.get('/api/version')
async def get_app_version():
    return {
        'version': VERSION,
        'deployment_id': DEPLOYMENT_ID,
    }


@router.get('/api/version/updates')
async def get_app_latest_release_version(user=Depends(get_verified_user)):
    return {'current': VERSION, 'latest': VERSION}


@router.get('/api/changelog')
async def get_app_changelog():
    return local_changelog()


@router.get('/api/usage')
async def get_current_usage(user=Depends(get_verified_user)):
    """Get current usage statistics for WeAI."""
    try:
        if not ENABLE_PUBLIC_ACTIVE_USERS_COUNT and user.role != 'admin':
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail='Access denied. Only administrators can view usage statistics.',
            )

        return {
            'model_ids': [
                normalize_group_id(model) if user.role != 'admin' and is_tier_group(model) else model
                for model in get_models_in_use()
                if user.role == 'admin' or is_tier_group(model)
            ],
            'user_count': await Users.get_active_user_count(),
        }
    except HTTPException:
        raise
    except Exception as e:
        log.error(f'Error getting usage statistics: {e}')
        raise HTTPException(status_code=500, detail='Internal Server Error')


def _sync_db_ping() -> None:
    """Verify the database is reachable with a simple SELECT 1 using a fresh pool connection."""
    with engine.connect() as conn:
        conn.execute(text('SELECT 1'))


async def async_db_ping() -> None:
    await asyncio.to_thread(_sync_db_ping)


@router.get('/health')
async def healthcheck():
    return {'status': True}


@router.get('/ready')
async def readiness_check(request: Request):
    """Return 200 only when the application is ready to accept traffic."""
    if not getattr(request.app.state, 'startup_complete', False):
        log.info('Readiness check failed: startup not complete')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Startup not complete',
        )

    try:
        await async_db_ping()
    except Exception as e:
        log.warning(f'Readiness check DB ping failed: {e!r}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Database not ready',
        )

    redis = request.app.state.redis
    if redis is not None:
        try:
            pong = await redis.ping()
            if pong is False:
                raise Exception('Redis PING returned False')
        except Exception as e:
            log.warning(f'Readiness check Redis ping failed: {e!r}')
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail='Redis not ready',
            )

    return {'status': True}


@router.get('/health/db')
async def check_db_health():
    """Verify database connectivity by issuing a lightweight ping."""
    await async_db_ping()
    return {'status': True}
