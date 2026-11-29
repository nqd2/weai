from __future__ import annotations

import asyncio
import copy
import json
import logging
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from uuid import uuid4

import aiohttp
import anyio.to_thread
from cryptography.fernet import InvalidToken
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    applications,
    status,
)
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response, StreamingResponse
from starlette_compress import CompressMiddleware
from starsessions import (
    SessionAutoloadMiddleware,
)
from starsessions import (
    SessionMiddleware as StarSessionsMiddleware,
)
from starsessions.stores.redis import RedisStore

from weai.config import (
    BYPASS_ADMIN_ACCESS_CONTROL,
    CACHE_DIR,
    CORS_ALLOW_ORIGIN,
    DEFAULT_LOCALE,
    ENABLE_ADMIN_ANALYTICS,
    # Admin
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_ADMIN_EXPORT,
    # OpenAI
    ENV,
    FRONTEND_BUILD_DIR,
    GOOGLE_DRIVE_API_KEY,
    GOOGLE_DRIVE_APP_ID,
    IFRAME_CSP,
    OAUTH_PROVIDERS,
    STATIC_DIR,
    THREAD_POOL_SIZE,
    THREAD_POOL_THREAD_NAME_PREFIX,
    WEAI_AUTH,
    WEAI_NAME,
    async_reset_config,
    seed_registered_defaults,
)
from weai.constants import ERROR_MESSAGES, TASKS
from weai.env import (
    AIOHTTP_CLIENT_SESSION_SSL,
    AUDIT_EXCLUDED_PATHS,
    AUDIT_INCLUDED_PATHS,
    AUDIT_LOG_LEVEL,
    BYPASS_MODEL_ACCESS_CONTROL,
    DEPLOYMENT_ID,
    ENABLE_AUDIT_GET_REQUESTS,
    ENABLE_COMPRESSION_MIDDLEWARE,
    ENABLE_CUSTOM_MODEL_FALLBACK,
    ENABLE_EASTER_EGGS,
    # OAuth Back-Channel Logout
    ENABLE_OAUTH_BACKCHANNEL_LOGOUT,
    ENABLE_OTEL,
    ENABLE_PLUGINS,
    ENABLE_PUBLIC_ACTIVE_USERS_COUNT,
    ENABLE_PYODIDE_FILE_PERSISTENCE,
    # SCIM
    ENABLE_SIGNUP_PASSWORD_CONFIRMATION,
    ENABLE_STAR_SESSIONS_MIDDLEWARE,
    ENABLE_TOOL_SERVERS,
    ENABLE_TOOLS,
    ENABLE_WEBSOCKET_SUPPORT,
    EXTERNAL_PWA_MANIFEST_URL,
    GLOBAL_LOG_LEVEL,
    INSTANCE_ID,
    LOG_FORMAT,
    MAX_BODY_LOG_SIZE,
    # Redis
    REDIS_KEY_PREFIX,
    REDIS_TASK_TTL,
    REDIS_URL,
    RESET_CONFIG_ON_START,
    SAFE_MODE,
    SCIM_TOKEN,
    USE_SLIM,
    VERSION,
    WEBSOCKET_HEARTBEAT_INTERVAL,
    WEBSOCKET_MANAGER,
    # Admin Account Runtime Creation
    WEAI_ADMIN_EMAIL,
    WEAI_ADMIN_NAME,
    WEAI_ADMIN_PASSWORD,
    WEAI_AUTH_TRUSTED_EMAIL_HEADER,
    WEAI_BUILD_HASH,
    WEAI_SECRET_KEY,
    WEAI_SESSION_COOKIE_SAME_SITE,
    WEAI_SESSION_COOKIE_SECURE,
)
from weai.events import (
    EVENTS,
    delete_event_webhook,
    get_event_webhooks,
    migrate_legacy_webhook_config,
    publish_event,
    upsert_event_webhook,
)
from weai.events import (
    get_event_catalog as get_event_catalog_items,
)
from weai.internal.db import engine, get_async_session
from weai.integrations.google_workspace.registry import PROVIDER as WORKSPACE_PROVIDER, configured_official_connection
from weai.models.access_grants import AccessGrants
from weai.models.channels import Channels
from weai.models.chats import ChatForm, Chats
from weai.models.config import Config
from weai.models.messages import Messages
from weai.models.models import Models, normalize_model_tags
from weai.models.groups import Groups, resolve_group_default_models
from weai.models.users import Users
from weai.routers import (
    analytics,
    auths,
    chat_tasks,
    chats,
    configs,
    files,
    folders,
    groups,
    images,
    knowledge,
    memories,
    mfa,
    models,
    notifications,
    openai,
    prompts,
    retrieval,
    search,
    skills,
    tasks,
    tools,
    users,
    utils,
)
from weai.routers.retrieval import (
    get_ef,
    get_embedding_function,
    get_reranking_function,
    get_rf,
)
from weai.socket.main import (
    MODELS,
    get_event_emitter,
    get_models_in_use,
    get_user_id_from_session_pool,
    periodic_session_pool_cleanup,
    periodic_socket_authentication,
    periodic_usage_pool_cleanup,
    redis_event_listener,
    sio,
)
from weai.socket.main import (
    app as socket_app,
)
from weai.tasks import (
    cleanup_task,
    create_task,
    has_active_tasks,
    redis_task_command_listener,
    redis_task_heartbeat,
)  # Import from tasks.py
from weai.utils import logger
from weai.utils.access_control import has_permission
from weai.utils.access_control.folders import has_folder_write_access
from weai.utils.actions import chat_action as chat_action_handler
from weai.utils.asgi_middleware import AppHTTPMiddleware, BrowserCORSMiddleware
from weai.utils.audit import AuditLevel, AuditLoggingMiddleware
from weai.utils.dev_wire_log import DevJsonWireMiddleware
from weai.utils.auth import (
    create_admin_user,
    decode_token,
    get_admin_user,
    get_http_authorization_cred,
    get_verified_user,
    is_valid_token,
)
from weai.utils.chat import (
    register_temporary_chat_session,
    chat_completed as chat_completed_handler,
)
from weai.utils.chat import (
    generate_chat_completion as chat_completion_handler,
)
from weai.utils.chat_id import (
    is_saved_chat_id,
    is_temporary_chat_id,
)
from weai.utils.chat_variables import (
    normalize_chat_variables,
)
from weai.utils.embeddings import generate_embeddings
from weai.utils.headers import get_headers_and_cookies
from weai.utils.json_codec import JSONCodec
from weai.utils.json_response import apply_orjson_http_json
from weai.utils.logger import start_logger
from weai.utils.middleware import (
    background_tasks_handler,
    build_chat_response_context,
    process_chat_payload,
    process_chat_response,
    publish_chat_failed_event,
)
from weai.utils.misc import get_response_error_detail, merge_model_params
from weai.utils.model_ids import strip_provider_model_prefix
from weai.utils.models import (
    check_model_access,
    get_all_base_models,
    get_all_models,
    get_filtered_models,
)
from weai.utils.payload import apply_model_controls
from weai.utils.oauth import (
    OAuthClientInformationFull,
    OAuthClientManager,
    OAuthManager,
    apply_connection_oauth_options,
    decrypt_data,
    encrypt_data,
    get_oauth_client_info_with_dynamic_client_registration,
    get_oauth_client_info_with_static_credentials,
    recover_oauth_client_metadata,
    resolve_oauth_client_info,
)
from weai.utils.recurrence import RecurrenceEvaluationTimeout
from weai.utils.redis import get_redis_client
from weai.utils.session_pool import cleanup_response, get_client_timeout, get_session, stream_wrapper
from weai.utils.tool_approval import (
    ResolveToolCallForm,
    build_tool_approval_resume_payload,
    resolve_tool_call_output,
)
from weai.utils.tools import set_tool_servers

if SAFE_MODE:
    print('SAFE MODE ENABLED')

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)


async def emit_chat_list_event(metadata: dict, chat_id: str):
    if not is_saved_chat_id(chat_id):
        return

    event_emitter = await get_event_emitter(metadata, update_db=False)
    if event_emitter:
        folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, metadata.get('user_id'))
        await event_emitter({'type': 'chat:list', 'data': {'chat_id': chat_id, 'folder_id': folder_id}})


_VALID_HOST_RE = re.compile(r'^[A-Za-z0-9.\-:\[\]]+$')


def _resolve_request_origin(scope: dict) -> str | None:
    """Resolve a sanitized ``scheme://host`` origin from request scope headers."""
    headers = Headers(scope=scope)
    host = (headers.get('x-forwarded-host') or headers.get('host') or '').split(',')[0].strip()
    if not host or host.startswith('.') or not _VALID_HOST_RE.match(host):
        return None

    scheme = headers.get('x-forwarded-proto', '').split(',')[0].strip().lower()
    if scheme not in ('http', 'https'):
        cf_visitor = headers.get('cf-visitor', '')
        if cf_visitor:
            try:
                cf_scheme = str(json.loads(cf_visitor).get('scheme', '')).lower()
                if cf_scheme in ('http', 'https'):
                    scheme = cf_scheme
            except (ValueError, TypeError, AttributeError):
                pass
    if scheme not in ('http', 'https'):
        scheme = str(scope.get('scheme', 'http')).lower()
    if scheme not in ('http', 'https'):
        return None
    return f'{scheme}://{host}'


def _inject_absolute_og_urls(html: str, origin: str) -> str:
    """Rewrite relative Open Graph and Twitter image/url tags to absolute URLs."""
    html = html.replace(
        '<meta property="og:url" content="/" />',
        f'<meta property="og:url" content="{origin}/" />',
    )
    html = html.replace(
        'content="/static/og-image.jpeg"',
        f'content="{origin}/static/og-image.jpeg"',
    )
    return html


class SPAStaticFiles(StaticFiles):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._html_cache: dict[tuple[str, int, int], str] = {}

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except (HTTPException, StarletteHTTPException) as ex:
            if ex.status_code == 404:
                if path.endswith('.js'):
                    # Return 404 for javascript files
                    raise ex
                else:
                    return await super().get_response('index.html', scope)
            else:
                raise ex

    def _read_html_cached(self, full_path: str, stat_result: os.stat_result) -> str:
        cache_key = (full_path, stat_result.st_mtime_ns, stat_result.st_size)
        cached = self._html_cache.get(cache_key)
        if cached is not None:
            return cached
        with open(full_path, encoding='utf-8') as f:
            html = f.read()
        self._html_cache.clear()
        self._html_cache[cache_key] = html
        return html

    def file_response(
        self, full_path: str, stat_result: os.stat_result, scope: dict, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        if full_path.endswith('.html'):
            # Stale cached HTML references chunks from an older build
            response.headers['Cache-Control'] = 'no-cache'
            if response.status_code != 304:
                origin = _resolve_request_origin(scope)
                if origin:
                    html = _inject_absolute_og_urls(
                        self._read_html_cached(full_path, stat_result),
                        origin,
                    )
                    encoded = html.encode('utf-8')
                    headers = dict(response.headers)
                    headers['content-length'] = str(len(encoded))
                    headers.pop('content-type', None)
                    body = b'' if scope.get('method') == 'HEAD' else encoded
                    return Response(
                        content=body,
                        status_code=status_code,
                        headers=headers,
                        media_type='text/html',
                    )
        return response


class CORSStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response


if LOG_FORMAT != 'json':
    print(f'WeAI v{VERSION}')
    if WEAI_BUILD_HASH != 'dev-build':
        print(f'Commit: {WEAI_BUILD_HASH}')


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Store reference to main event loop for sync->async calls (e.g., embedding generation)
    # This allows sync functions to schedule work on the main loop without blocking health checks
    app.state.main_loop = asyncio.get_running_loop()

    if THREAD_POOL_SIZE and THREAD_POOL_SIZE > 0:
        # asyncio offloads bypass AnyIO's limiter, so configure both before the first offload.
        anyio.to_thread.current_default_thread_limiter().total_tokens = THREAD_POOL_SIZE
        app.state.main_loop.set_default_executor(
            ThreadPoolExecutor(
                max_workers=THREAD_POOL_SIZE,
                thread_name_prefix=THREAD_POOL_THREAD_NAME_PREFIX,
            )
        )

    app.state.instance_id = INSTANCE_ID
    start_logger()

    # Agent Runtime V2 fail-closed persistence and storage validation
    from weai.persistence.v2.environment import validate_async_startup_or_exit
    from weai.persistence.v2.storage import validate_storage_startup_or_exit

    await validate_async_startup_or_exit()
    validate_storage_startup_or_exit()

    if RESET_CONFIG_ON_START:
        await async_reset_config()

    await seed_registered_defaults()
    await app.state.oauth_manager.initialize()
    from weai.utils.mfa import validate_mfa_configuration

    await validate_mfa_configuration()
    await initialize_runtime_config(app)
    from weai.agent_runtime.runtime import AgentRuntime

    app.state.agent_runtime = AgentRuntime.configured()
    await app.state.agent_runtime.recover_expired_turns()
    app.state.agent_runtime_recovery = asyncio.create_task(agent_runtime_recovery_loop(app.state.agent_runtime))
    await migrate_legacy_webhook_config()
    request = Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': '/internal',
            'query_string': b'',
            'headers': [],
            'scheme': 'http',
            'app': app,
        }
    )
    app.state.revision_outbox_dispatcher = asyncio.create_task(revision_outbox_dispatch_loop(app))
    await publish_event(request, EVENTS.SYSTEM_STARTUP_STARTED, source='system')

    # Create admin account from env vars if specified and no users exist
    if WEAI_ADMIN_EMAIL and WEAI_ADMIN_PASSWORD:
        if await create_admin_user(WEAI_ADMIN_EMAIL, WEAI_ADMIN_PASSWORD, WEAI_ADMIN_NAME):
            # Disable signup since we now have an admin
            await Config.upsert({'ui.enable_signup': False})

    app.state.redis = get_redis_client(async_mode=True)

    if app.state.redis is not None:
        app.state.redis_task_command_listener = asyncio.create_task(redis_task_command_listener(app))
        if REDIS_TASK_TTL > 0:
            app.state.redis_task_heartbeat = asyncio.create_task(redis_task_heartbeat(app))

    if WEBSOCKET_MANAGER == 'redis':
        app.state.redis_event_listener = asyncio.create_task(redis_event_listener())
        # socket.io only starts listening on its first connect; event call answers need it earlier
        sio.manager_initialized = True
        sio.manager.initialize()

    app.state.periodic_socket_authentication = asyncio.create_task(periodic_socket_authentication())
    app.state.periodic_usage_pool_cleanup = asyncio.create_task(periodic_usage_pool_cleanup())
    app.state.periodic_session_pool_cleanup = asyncio.create_task(periodic_session_pool_cleanup())

    if await Config.get('models.base_models_cache'):
        try:
            await get_all_models(
                Request(
                    # Creating a mock request object to pass to get_all_models
                    {
                        'type': 'http',
                        'asgi.version': '3.0',
                        'asgi.spec_version': '2.0',
                        'method': 'GET',
                        'path': '/internal',
                        'query_string': b'',
                        'headers': Headers({}).raw,
                        'client': ('127.0.0.1', 12345),
                        'server': ('127.0.0.1', 80),
                        'scheme': 'http',
                        'app': app,
                    }
                ),
                None,
            )
        except Exception as e:
            log.warning(f'Failed to pre-fetch models at startup: {e}')

    # Pre-fetch tool server specs so the first request doesn't pay the latency cost
    if ENABLE_TOOL_SERVERS and await Config.get('tool_server.connections', []):
        mock_request = Request(
            {
                'type': 'http',
                'asgi.version': '3.0',
                'asgi.spec_version': '2.0',
                'method': 'GET',
                'path': '/internal',
                'query_string': b'',
                'headers': Headers({}).raw,
                'client': ('127.0.0.1', 12345),
                'server': ('127.0.0.1', 80),
                'scheme': 'http',
                'app': app,
            }
        )

        log.info('Initializing tool servers...')
        try:
            await set_tool_servers(mock_request)
            log.info('Initialized %s tool server(s)', len(app.state.TOOL_SERVERS))
        except Exception as e:
            log.warning(f'Failed to initialize tool servers at startup: {e}')

    # Mark application as ready to accept traffic from a startup perspective.
    app.state.startup_complete = True
    await publish_event(request, EVENTS.SYSTEM_STARTUP_COMPLETED, source='system')

    yield

    await publish_event(request, EVENTS.SYSTEM_SHUTDOWN_STARTED, source='system')
    # Shutdown: clean up shared resources
    from weai.utils.session_pool import close_session

    await close_session()

    if hasattr(app.state, 'redis_task_command_listener'):
        app.state.redis_task_command_listener.cancel()

    if hasattr(app.state, 'redis_task_heartbeat'):
        app.state.redis_task_heartbeat.cancel()

    if hasattr(app.state, 'redis_event_listener'):
        app.state.redis_event_listener.cancel()

    app.state.periodic_socket_authentication.cancel()
    app.state.periodic_usage_pool_cleanup.cancel()
    app.state.periodic_session_pool_cleanup.cancel()
    if hasattr(app.state, 'revision_outbox_dispatcher'):
        app.state.revision_outbox_dispatcher.cancel()
        try:
            await app.state.revision_outbox_dispatcher
        except asyncio.CancelledError:
            pass
    if hasattr(app.state, 'agent_runtime_recovery'):
        app.state.agent_runtime_recovery.cancel()
        try:
            await app.state.agent_runtime_recovery
        except asyncio.CancelledError:
            pass

    await publish_event(request, EVENTS.SYSTEM_SHUTDOWN_COMPLETED, source='system')


async def agent_runtime_recovery_loop(runtime, *, interval_seconds: int = 15):
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await runtime.recover_expired_turns()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Agent runtime recovery scan failed')


async def revision_outbox_dispatch_loop(app: FastAPI, *, interval_seconds: int = 3):
    """Recover revision events committed before a request could publish them."""
    from weai.internal.db import AsyncSessionLocal
    from weai.documents.revision_service import dispatch_pending_outbox

    request = Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': '/internal/revision-outbox',
            'query_string': b'',
            'headers': [],
            'scheme': 'http',
            'app': app,
        }
    )
    while True:
        try:
            async with AsyncSessionLocal() as db:
                await dispatch_pending_outbox(db, request)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Revision outbox recovery scan failed')
        await asyncio.sleep(interval_seconds)


# ENABLE_ORJSON: orjson for request-body parsing and JSONResponse bodies;
# response_model routes keep FastAPI's Pydantic fast path either way.
apply_orjson_http_json()

app = FastAPI(
    title='WeAI',
    docs_url='/docs' if ENV == 'dev' else None,
    openapi_url='/openapi.json' if ENV == 'dev' else None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.exception_handler(RecurrenceEvaluationTimeout)
async def recurrence_timeout_handler(request: Request, exc: RecurrenceEvaluationTimeout):
    return JSONResponse(status_code=400, content={'detail': str(exc)})


# Used by readiness checks to gate traffic until startup work is done.
app.state.startup_complete = False

# For WeAI OIDC/OAuth2
oauth_manager = OAuthManager(app)
app.state.oauth_manager = oauth_manager

# For Integrations
oauth_client_manager = OAuthClientManager(app)
app.state.oauth_client_manager = oauth_client_manager

app.state.instance_id = None
app.state.redis = None

app.state.WEAI_NAME = WEAI_NAME
app.state.EXTERNAL_PWA_MANIFEST_URL = EXTERNAL_PWA_MANIFEST_URL


# OpenTelemetry

if ENABLE_OTEL:
    from weai.utils.telemetry.setup import setup as setup_opentelemetry

    setup_opentelemetry(app=app, db_engine=engine)


# OpenAI


app.state.OPENAI_MODELS = {}

# Tool servers

app.state.TOOL_SERVERS = []

# Terminal server

app.state.TERMINAL_SERVERS = []

# SCIM

app.state.SCIM_TOKEN = SCIM_TOKEN

# Models

app.state.BASE_MODELS = []

# WebUI


async def initialize_runtime_config(app: FastAPI):
    # Migrate legacy access_control → access_grants on boot.
    from weai.utils.access_control import migrate_access_control

    connections = await Config.get('tool_server.connections', []) or []
    if any('access_control' in c.get('config', {}) for c in connections):
        for connection in connections:
            migrate_access_control(connection.get('config', {}))
        await Config.upsert({'tool_server.connections': connections})

    for tool_server_connection in connections if ENABLE_TOOL_SERVERS else []:
        if tool_server_connection.get('type', 'openapi') == 'mcp':
            server_id = (tool_server_connection.get('info') or {}).get('id')
            auth_type = tool_server_connection.get('auth_type', 'none')

            if server_id and auth_type in ('oauth_2.1', 'oauth_2.1_static'):
                try:
                    oauth_client_info = resolve_oauth_client_info(tool_server_connection)
                    oauth_client_info = await recover_oauth_client_metadata(tool_server_connection, oauth_client_info)
                    oauth_client_info = apply_connection_oauth_options(tool_server_connection, oauth_client_info)
                    app.state.oauth_client_manager.add_client(
                        f'mcp:{server_id}',
                        OAuthClientInformationFull(**oauth_client_info),
                    )
                except InvalidToken:
                    log.error(
                        'Error adding OAuth client for MCP tool server %s: InvalidToken. '
                        'Stored OAuth client data is invalid; reconnect this tool server.',
                        server_id,
                    )
                except Exception as e:
                    log.error(
                        'Error adding OAuth client for MCP tool server %s: %s',
                        server_id,
                        f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
                    )

    arena_models = await Config.get('evaluation.arena.models', []) or []
    if any('access_control' in m.get('meta', {}) for m in arena_models):
        for model in arena_models:
            migrate_access_control(model.get('meta', {}))
        await Config.upsert({'evaluation.arena.models': arena_models})

    app.state.EMBEDDING_FUNCTION = None
    app.state.RERANKING_FUNCTION = None
    app.state.ef = None
    app.state.rf = None
    app.state.YOUTUBE_LOADER_TRANSLATION = None

    try:
        rag_config = await Config.get_many(
            'rag.embedding_engine',
            'rag.embedding_model',
            'rag.enable_hybrid_search',
            'rag.bypass_embedding_and_retrieval',
            'rag.reranking_engine',
            'rag.reranking_model',
            'rag.external_reranker_url',
            'rag.external_reranker_api_key',
            'rag.external_reranker_timeout',
        )
        app.state.ef = get_ef(rag_config.get('rag.embedding_engine'), rag_config.get('rag.embedding_model'))
        if rag_config.get('rag.enable_hybrid_search') and not rag_config.get('rag.bypass_embedding_and_retrieval'):
            app.state.rf = get_rf(
                rag_config.get('rag.reranking_engine'),
                rag_config.get('rag.reranking_model'),
                rag_config.get('rag.external_reranker_url'),
                rag_config.get('rag.external_reranker_api_key'),
                rag_config.get('rag.external_reranker_timeout'),
            )
        else:
            app.state.rf = None
    except Exception as e:
        log.error(f'Error updating models: {e}')
        app.state.rf = None

    rag_config = await Config.get_many(
        'rag.embedding_engine',
        'rag.embedding_model',
        'rag.openai.api_base_url',
        'rag.azure_openai.base_url',
        'rag.openai.api_key',
        'rag.azure_openai.api_key',
        'rag.embedding_batch_size',
        'rag.azure_openai.api_version',
        'rag.enable_async_embedding',
        'rag.embedding_concurrent_requests',
        'rag.reranking_engine',
        'rag.reranking_model',
        'rag.reranking_batch_size',
    )
    embedding_engine = rag_config.get('rag.embedding_engine')
    if embedding_engine == 'ollama':
        log.error('Ollama embeddings are disabled; configure OpenAI-compatible or Azure OpenAI embeddings.')
        app.state.ef = None
        app.state.EMBEDDING_FUNCTION = None
    else:
        app.state.EMBEDDING_FUNCTION = get_embedding_function(
            embedding_engine,
            rag_config.get('rag.embedding_model'),
            embedding_function=app.state.ef,
            url=(
                rag_config.get('rag.openai.api_base_url')
                if embedding_engine == 'openai'
                else rag_config.get('rag.azure_openai.base_url')
            ),
            key=(
                rag_config.get('rag.openai.api_key')
                if embedding_engine == 'openai'
                else rag_config.get('rag.azure_openai.api_key')
            ),
            embedding_batch_size=rag_config.get('rag.embedding_batch_size'),
            azure_api_version=(
                rag_config.get('rag.azure_openai.api_version') if embedding_engine == 'azure_openai' else None
            ),
            enable_async=rag_config.get('rag.enable_async_embedding'),
            concurrent_requests=rag_config.get('rag.embedding_concurrent_requests'),
        )

    app.state.RERANKING_FUNCTION = get_reranking_function(
        rag_config.get('rag.reranking_engine'),
        rag_config.get('rag.reranking_model'),
        reranking_function=app.state.rf,
        reranking_batch_size=rag_config.get('rag.reranking_batch_size'),
    )


# Audio


app.state.faster_whisper_model = None
app.state.speech_synthesiser = None
app.state.speech_speaker_embeddings_dataset = None


# WebUI

app.state.MODELS = MODELS

# Add the middleware to the app
try:
    audit_level = AuditLevel(AUDIT_LOG_LEVEL)
except ValueError as e:
    logger.error(f'Invalid audit level: {AUDIT_LOG_LEVEL}. Error: {e}')
    audit_level = AuditLevel.NONE

# Added before CompressMiddleware so audit sits inside compression and
# captures response bodies before they are compressed (last added runs
# outermost).
if audit_level != AuditLevel.NONE:
    app.add_middleware(
        AuditLoggingMiddleware,
        audit_level=audit_level,
        excluded_paths=AUDIT_EXCLUDED_PATHS,
        included_paths=AUDIT_INCLUDED_PATHS,
        audit_get_requests=ENABLE_AUDIT_GET_REQUESTS,
        max_body_size=MAX_BODY_LOG_SIZE,
    )

app.add_middleware(DevJsonWireMiddleware)

if ENABLE_COMPRESSION_MIDDLEWARE:
    app.add_middleware(CompressMiddleware)


# Use pure ASGI middleware to avoid BaseHTTPMiddleware cancellation of in-flight DB work.
# See weai.utils.asgi_middleware for the disconnect and cleanup rationale.
app.add_middleware(AppHTTPMiddleware)


app.add_middleware(
    BrowserCORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGIN,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)


app.mount('/ws', socket_app)


app.include_router(openai.router, prefix='/openai', tags=['openai'])


app.include_router(tasks.router, prefix='/api/v1/tasks', tags=['tasks'])
app.include_router(chat_tasks.router)
app.include_router(images.router, prefix='/api/v1/images', tags=['images'])

app.include_router(retrieval.router, prefix='/api/v1/retrieval', tags=['retrieval'])

app.include_router(configs.router, prefix='/api/v1/configs', tags=['configs'])

app.include_router(auths.router, prefix='/api/v1/auths', tags=['auths'])
app.include_router(mfa.router, prefix='/api/v1/auths/mfa', tags=['auths'])
app.include_router(users.router, prefix='/api/v1/users', tags=['users'])


app.include_router(chats.router, prefix='/api/v1/chats', tags=['chats'])
app.include_router(search.router, prefix='/api/v1/search', tags=['search'])


app.include_router(
    models.router, prefix='/api/v1/models', tags=['models'], dependencies=[Depends(get_admin_user)]
)
app.include_router(notifications.router, prefix='/api/v1/notifications', tags=['notifications'])
app.include_router(knowledge.router, prefix='/api/v1/knowledge', tags=['knowledge'])
app.include_router(prompts.router, prefix='/api/v1/prompts', tags=['prompts'])
app.include_router(tools.router, prefix='/api/v1/tools', tags=['tools'])
app.include_router(skills.router, prefix='/api/v1/skills', tags=['skills'])

app.include_router(memories.router, prefix='/api/v1/memories', tags=['memories'])
app.include_router(folders.router, prefix='/api/v1/folders', tags=['folders'])
app.include_router(groups.router, prefix='/api/v1/groups', tags=['groups'])
app.include_router(files.router, prefix='/api/v1/files', tags=['files'])
from weai.releases.release_routes import local_changelog, router as release_router
from weai.documents.routes import router as document_router
from weai.model_routing.tier_routes import router as tier_router
from weai.model_routing.tier_service import (
    GROUPS,
    authorize_model,
    is_tier_group,
    normalize_group_id,
    policy_error,
    virtual_catalog,
    virtual_model,
)
from weai.persistence.v2.routes import router as v2_document_router

app.include_router(tier_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-tiers'])
app.include_router(release_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-release'])
app.include_router(document_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-documents'])
app.include_router(v2_document_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-documents-v2'])
if ENABLE_ADMIN_ANALYTICS:
    app.include_router(analytics.router, prefix='/api/v1/analytics', tags=['analytics'])
app.include_router(utils.router, prefix='/api/v1/utils', tags=['utils'])


# Chat Endpoints


@app.get('/api/models')
@app.get('/api/v1/models')  # Experimental: Compatibility with OpenAI API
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


@app.get('/api/models/base')
async def get_base_models(request: Request, user=Depends(get_admin_user)):
    models = await get_all_base_models(request, user=user)
    return {'data': models}


class ModelUnloadForm(BaseModel):
    model: str


@app.post('/api/models/unload')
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

    # OpenAI-compatible providers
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
            await openai.clear_models_cache(request)
            return result
        else:
            raise HTTPException(
                status_code=400,
                detail=f'Provider "{provider or "default"}" does not support model unloading',
            )

    raise HTTPException(status_code=404, detail=f'Model "{model_id}" not found')


# Embeddings


@app.post('/api/embeddings')
@app.post('/api/v1/embeddings')  # Experimental: Compatibility with OpenAI API
async def embeddings(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """
    OpenAI-compatible embeddings endpoint.

    This handler:
      - Performs user/model checks and dispatches to the correct backend.
      - Supports OpenAI-compatible providers, arena models, pipelines, and custom providers.

    Args:
        request (Request): Request context.
        form_data (dict): OpenAI-like payload (e.g., {"model": "...", "input": [...]})
        user (UserModel): Authenticated user.

    Returns:
        dict: OpenAI-compatible embeddings response.
    """
    # Make sure models are loaded in app state
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)
    # Use generic dispatcher in utils.embeddings
    return await generate_embeddings(request, form_data, user)


async def _set_direct_model(request: Request, model_item: dict, user) -> None:
    if user.role != 'admin':
        raise policy_error('entitlement_missing', 403)
    model_meta = (model_item.get('info') or {}).get('meta') or {}
    knowledge_items = model_meta.get('knowledge')
    if knowledge_items:
        from weai.utils.access_control.files import get_accessible_folder_files

        model_meta['knowledge'] = await get_accessible_folder_files(knowledge_items, user)
    request.state.direct = True
    request.state.model = model_item


async def _resolve_chat_model(request: Request, user, model_id: str | None, model_item: dict):
    await authorize_model(user, model_id)
    if user.role != 'admin' and model_item.get('direct'):
        raise policy_error('entitlement_missing', 403)
    if isinstance(model_id, str) and is_tier_group(model_id):
        return virtual_model(normalize_group_id(model_id)), None, None, False
    model_info = None
    fallback_model = None
    missing_base_model = False
    if not model_item.get('direct', False):
        if model_id not in request.app.state.MODELS:
            raise Exception('Model not found')

        model = request.app.state.MODELS[model_id]
        model_info = await Models.get_model_by_id(model_id)
        missing_base_model = bool(
            model_info and model_info.base_model_id and model_info.base_model_id not in request.app.state.MODELS
        )

        if missing_base_model and ENABLE_CUSTOM_MODEL_FALLBACK:
            fallback_model_id = next(
                (
                    model_id.strip()
                    for model_id in ((await Config.get('ui.default_models')) or '').split(',')
                    if model_id.strip()
                ),
                None,
            )
            if fallback_model_id:
                fallback_model = request.app.state.MODELS.get(fallback_model_id)

        # Check if user has access to the model
        if not BYPASS_MODEL_ACCESS_CONTROL and (user.role != 'admin' or not BYPASS_ADMIN_ACCESS_CONTROL):
            try:
                access_model_info = (
                    model_info.model_copy(update={'base_model_id': None})
                    if fallback_model is not None
                    else model_info
                )
                await check_model_access(user, model, model_info=access_model_info)
                if fallback_model is not None:
                    await check_model_access(user, fallback_model)
            except Exception as e:
                raise e
    else:
        model = model_item
        await _set_direct_model(request, model, user)

    return model, model_info, fallback_model, missing_base_model


@app.post('/api/chat/completions')
@app.post('/api/v1/chat/completions')  # Experimental: Compatibility with OpenAI API
async def chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    if user.role == 'admin' and not request.app.state.MODELS:
        await get_all_models(request, user=user)

    model_id = form_data.get('model', None)
    request.state.model_id = model_id
    model_item = form_data.pop('model_item', {})
    if not isinstance(model_item, dict):
        raise HTTPException(400, 'Invalid model item')
    tasks = form_data.pop('background_tasks', None)

    metadata = {}
    try:
        model, model_info, fallback_model, missing_base_model = await _resolve_chat_model(
            request, user, model_id, model_item
        )

        # Read before the fallback below can rebind model to a different one.
        model_capabilities = ((model.get('info') or {}).get('meta') or {}).get('capabilities') or {}

        # Model params: global defaults as base, per-model overrides win
        default_model_params = copy.deepcopy(await Config.get('models.default_params', {}) or {})
        model_info_params = merge_model_params(
            default_model_params,
            model_info.params.model_dump() if model_info and model_info.params else {},
        )
        model_info_params.pop('model_controls', None)
        request_params = {key: value for key, value in (form_data.get('params') or {}).items() if value is not None}
        model_controls = request_params.pop('model_controls', {})
        if not isinstance(model_controls, dict):
            raise HTTPException(400, 'Model control options must be keyed by model.')
        model_controls = {} if form_data.get('automation_id') else model_controls
        if missing_base_model and model_controls.get(model_id):
            raise HTTPException(400, 'Model control options cannot be applied to the fallback model.')
        if model_info_params or request_params:
            form_data['params'] = merge_model_params(model_info_params, request_params)

        # Check base model existence for custom models
        if missing_base_model:
            if fallback_model is None:
                raise Exception('Model not found')
            # Update model and form_data so routing uses the fallback model's type
            model = fallback_model
            form_data['model'] = fallback_model['id']

        # Chat Params
        stream_delta_chunk_size = form_data.get('params', {}).get('stream_delta_chunk_size')
        reasoning_tags = form_data.get('params', {}).get('reasoning_tags')
        compact_token_threshold = form_data.get('params', {}).get('compact_token_threshold')

        # Model Params
        if model_info_params.get('stream_response') is not None:
            form_data['stream'] = model_info_params.get('stream_response')

        # Providers only report token counts when asked, so ask on every caller's behalf.
        if form_data.get('stream') and model_capabilities.get('usage'):
            form_data['stream_options'] = {**(form_data.get('stream_options') or {}), 'include_usage': True}

        if model_info_params.get('stream_delta_chunk_size'):
            stream_delta_chunk_size = model_info_params.get('stream_delta_chunk_size')

        if model_info_params.get('reasoning_tags') is not None:
            reasoning_tags = model_info_params.get('reasoning_tags')

        if model_info_params.get('compact_token_threshold') is not None:
            compact_token_threshold = model_info_params.get('compact_token_threshold')

        # parent_id signals intent:
        #   null   → new chat (root message, no parent)
        #   value  → follow-up (user message's parentId = prev assistant)
        #   absent → legacy caller, no chat management
        is_new_chat = 'parent_id' in form_data and form_data['parent_id'] is None and not form_data.get('chat_id')
        parent_id = form_data.pop('parent_id', None)
        form_data.pop('new_chat', None)  # Legacy field

        # Multi-model message_ids: list of {model_id, message_id} entries.
        # Supports both the new array format and legacy dict format for backward compat.
        message_ids = form_data.pop('message_ids', None)
        if isinstance(message_ids, list):
            # New format: [{"model_id": ..., "message_id": ...}, ...]
            form_data.pop('id', None)
        elif isinstance(message_ids, dict):
            # Legacy dict format: {model_id: message_id} — convert to list
            message_ids = [{'model_id': k, 'message_id': v} for k, v in message_ids.items()]
            form_data.pop('id', None)
        else:
            # Single-model fallback
            message_ids = [{'model_id': model_id, 'message_id': form_data.pop('id', None)}]

        if user.role != 'admin':
            for entry in message_ids:
                if not isinstance(entry, dict):
                    raise HTTPException(400, 'Invalid message ID')
                await authorize_model(user, entry.get('model_id'))

        user_message = form_data.pop('user_message', None) or form_data.pop('parent_message', None)
        chat_id = form_data.pop('chat_id', None) or ''
        chat_variables = form_data.pop('chat_variables', None)
        existing_chat = await Chats.get_chat_by_id(chat_id) if is_saved_chat_id(chat_id) else None
        if existing_chat and existing_chat.user_id != user.id:
            chat_variables = {}
        elif chat_variables is None:
            chat_variables = existing_chat.variables if existing_chat else {}

        chat_variables = normalize_chat_variables(chat_variables)

        # Drop tool_servers if caller lacks features.direct_tool_servers —
        # mirrors the storage-side strip in user/settings/update.
        tool_servers = form_data.pop('tool_servers', None)
        if (
            tool_servers
            and user.role != 'admin'
            and not await has_permission(
                user.id,
                'features.direct_tool_servers',
                await Config.get('user.permissions'),
            )
        ):
            tool_servers = None
        if tool_servers and not await Config.get('direct.integrations.enable', False):
            tool_servers = None

        automation_id = form_data.pop('automation_id', None)
        tool_approval_mode = (
            'full'
            if automation_id or chat_id.startswith('channel:')
            else (
                form_data.get('params', {}).get('tool_approval_mode')
                if await Config.get('chat.tool_permissions.enable', False)
                else 'full'
            )
            or 'full'
        )

        approval_resume = getattr(request.state, 'tool_approval_resume', None)
        metadata = {
            'tool_approval_resume': approval_resume[2]
            if approval_resume and approval_resume[:2] == (chat_id, form_data.get('assistant_message_id'))
            else None,
            'user_id': user.id,
            'user_agent': request.headers.get('user-agent', '') or '',
            'internal': getattr(request.state, 'internal', False) is True,
            'chat_id': chat_id,
            'user_message': user_message,
            'user_message_id': user_message.get('id') if user_message else None,
            'assistant_message_id': form_data.pop('assistant_message_id', None),
            'continuation_id': form_data.pop('continuation_id', None),
            'regeneration_message_id': form_data.pop('regeneration_message_id', None),
            'session_id': form_data.pop('session_id', None),
            'automation_id': automation_id,
            'folder_id': form_data.pop('folder_id', None),
            'filter_ids': form_data.pop('filter_ids', []),
            'tool_ids': form_data.get('tool_ids', None),
            'tool_servers': tool_servers,
            'files': form_data.get('files', None),
            'features': form_data.get('features', {}),
            'variables': form_data.get('variables', {}),
            'chat_variables': chat_variables,
            # Later requests rebuild generated instructions from this original chat context.
            'chat_context': {
                **copy.deepcopy(getattr(request.state, 'chat_context', None) or {}),
                'messages': copy.deepcopy(
                    [message for message in form_data.get('messages', []) if message.get('role') == 'system']
                ),
                'params': {'system': request_params['system']} if 'system' in request_params else {},
                'chat_variables': copy.deepcopy(chat_variables),
            },
            'model': model,
            'direct': model_item.get('direct', False),
            'params': {
                'stream_delta_chunk_size': stream_delta_chunk_size,
                'reasoning_tags': reasoning_tags,
                'compact_token_threshold': compact_token_threshold,
                'function_calling': (
                    form_data.get('params', {}).get('function_calling')
                    or model_info_params.get('function_calling')
                    or 'native'
                ),
                'tool_approval_mode': tool_approval_mode,
                'model_controls': model_controls,
            },
        }

        if is_new_chat:
            metadata['chat_id'] = str(uuid4())

        if is_temporary_chat_id(metadata.get('chat_id')):
            session_id = metadata.get('session_id')
            if not isinstance(session_id, str) or not await register_temporary_chat_session(
                request.app.state.redis,
                metadata['chat_id'],
                user.id,
                session_id,
                get_user_id_from_session_pool(session_id),
                create=True,
            ):
                raise HTTPException(status_code=404, detail='Temporary chat expired or unavailable')

        initial_title_generation = None
        if is_new_chat and tasks and TASKS.TITLE_GENERATION in tasks:
            initial_title_generation = tasks.pop(TASKS.TITLE_GENERATION)

        if metadata.get('chat_id') and user:
            chat_id = metadata['chat_id']

            # Gate channel: branch — caller needs write access on the channel, and the
            # supplied message_id must belong to that channel and be the caller's own.
            if chat_id.startswith('channel:'):
                channel_id = chat_id.removeprefix('channel:')
                channel = await Channels.get_channel_by_id(channel_id)
                if not channel:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=ERROR_MESSAGES.NOT_FOUND,
                    )
                if user.role != 'admin':
                    if channel.type in ['group', 'dm']:
                        if not await Channels.is_user_channel_member(channel.id, user.id):
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail=ERROR_MESSAGES.DEFAULT(),
                            )
                    else:
                        if not await AccessGrants.has_access(
                            user_id=user.id,
                            resource_type='channel',
                            resource_id=channel.id,
                            permission='write',
                        ):
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail=ERROR_MESSAGES.DEFAULT(),
                            )
                for entry in message_ids:
                    target_message_id = entry.get('message_id')
                    if not target_message_id:
                        continue
                    target_message = await Messages.get_message_by_id(target_message_id)
                    if target_message and (
                        target_message.channel_id != channel.id
                        # Write access is not authorship — block cross-member edits.
                        or (user.role != 'admin' and target_message.user_id != user.id)
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail=ERROR_MESSAGES.DEFAULT(),
                        )

            if is_saved_chat_id(chat_id):
                if is_new_chat:
                    # The chat created below is persisted with this folder_id.
                    folder_id = metadata['folder_id']
                    if folder_id is not None and not await has_folder_write_access(user.id, folder_id):
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail=ERROR_MESSAGES.NOT_FOUND,
                        )

                    # Build the full history upfront with ALL assistant placeholders
                    user_message = metadata.get('user_message') or {}
                    user_message_id = user_message.get('id') if user_message else None

                    history_messages = {}
                    all_assistant_ids = [entry['message_id'] for entry in message_ids if entry.get('message_id')]

                    if user_message_id and user_message:
                        user_message['childrenIds'] = all_assistant_ids
                        user_message['user_id'] = user.id
                        user_message['user'] = {'id': user.id, 'name': user.name}
                        history_messages[user_message_id] = user_message

                    for entry in message_ids:
                        target_model_id = entry['model_id']
                        assistant_message_id = entry['message_id']
                        if assistant_message_id:
                            assistant_message = {
                                'id': assistant_message_id,
                                'parentId': user_message_id,
                                'childrenIds': [],
                                'role': 'assistant',
                                'content': '',
                                'done': False,
                                'model': target_model_id,
                                'timestamp': int(time.time()),
                            }
                            # Preserve the side-by-side column index so duplicate
                            # models don't collapse into one another on reload.
                            if entry.get('modelIdx') is not None:
                                assistant_message['modelIdx'] = entry['modelIdx']
                            history_messages[assistant_message_id] = assistant_message

                    await Chats.insert_new_chat(
                        chat_id,
                        user.id,
                        ChatForm(
                            chat={
                                'id': chat_id,
                                'title': 'New Chat',
                                'models': [entry['model_id'] for entry in message_ids],
                                'history': {
                                    'currentId': all_assistant_ids[0] if all_assistant_ids else user_message_id,
                                    'messages': history_messages,
                                },
                                'messages': [
                                    {'role': 'user', 'content': user_message.get('content', '')},
                                ]
                                if user_message_id
                                else [],
                                'files': metadata.get('files') or [],
                                'tags': [],
                                'timestamp': int(time.time() * 1000),
                            },
                            variables=chat_variables,
                            folder_id=metadata.get('folder_id'),
                        ),
                    )
                    await publish_event(
                        request,
                        EVENTS.CHAT_CREATED,
                        actor=user,
                        subject_id=chat_id,
                        data={'title': 'New Chat'},
                    )
                    await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                    if user_message_id:
                        await publish_event(
                            request,
                            EVENTS.MESSAGE_CREATED,
                            actor=user,
                            subject_id=user_message_id,
                            data={
                                'chat_id': chat_id,
                                'role': 'user',
                                'content_preview': user_message.get('content', '')[:300],
                            },
                        )
                    for entry in message_ids:
                        assistant_message_id = entry.get('message_id')
                        if assistant_message_id:
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=assistant_message_id,
                                data={
                                    'chat_id': chat_id,
                                    'role': 'assistant',
                                    'model': entry.get('model_id'),
                                },
                            )

                    # Insert chat files from user message if any
                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        try:
                            await Chats.insert_chat_files(
                                chat_id,
                                user_message_id,
                                [
                                    file_item.get('id')
                                    for file_item in user_message_files
                                    if file_item.get('type') == 'file'
                                ],
                                user.id,
                            )
                        except Exception as e:
                            log.debug('Error inserting chat files: %s', e)
                            pass

                    if initial_title_generation is not None and all_assistant_ids:
                        title_metadata = {
                            **metadata,
                            'message_id': all_assistant_ids[0],
                        }
                        event_emitter = await get_event_emitter(title_metadata, update_db=False)
                        title_ctx = {
                            'request': request,
                            'form_data': form_data,
                            'user': user,
                            'metadata': title_metadata,
                            'tasks': {TASKS.TITLE_GENERATION: initial_title_generation},
                            'event_emitter': event_emitter,
                        }

                        async def run_initial_title_generation():
                            try:
                                await background_tasks_handler(title_ctx)
                            except Exception:
                                log.exception('Error generating initial chat title')

                        asyncio.create_task(run_initial_title_generation())
                else:
                    chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
                    if not chat:
                        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)

                    user_message = metadata.get('user_message') or {}
                    assistant_message_id = metadata.get('assistant_message_id')
                    if assistant_message_id:
                        message = await Chats.get_message_by_id_and_message_id(chat_id, assistant_message_id)
                        if not message or (message.get('user_id') or chat.user_id) != user.id:
                            raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
                        if any(entry.get('message_id') != assistant_message_id for entry in message_ids):
                            raise HTTPException(status_code=400, detail='Invalid response ID.')
                        metadata['user_message_id'] = message.get('parentId')
                    else:
                        turn = await Chats.insert_chat_turn(chat_id, user, user_message, message_ids)
                        event_emitter = await get_event_emitter(
                            {**metadata, 'message_id': turn['currentId']}, update_db=False
                        )
                        turn['messages'] = {
                            mid: {key: value for key, value in message.items() if key != 'meta'}
                            for mid, message in turn['messages'].items()
                        }
                        await event_emitter({'type': 'chat:messages', 'data': turn})
                        user_message_id = user_message.get('id')
                        await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                        for message_id, message in turn['messages'].items():
                            if message_id != user_message_id and message.get('parentId') != user_message_id:
                                continue
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=message_id,
                                data={'chat_id': chat_id, 'role': message['role'], 'model': message.get('model')},
                            )
                        if user_message_id and not (
                            getattr(request.state, 'internal', False)
                            or (user_message.get('meta') or {}).get('internal')
                        ):
                            try:
                                from weai.utils.timers import cancel_timers_for_chat

                                await cancel_timers_for_chat(chat_id, 'chat.user_message', user.id)
                            except Exception:
                                log.exception('Failed to cancel chat.user_message timers for chat %s', chat_id)

                    if chat.user_id == user.id:
                        selected_chat_models = user_message.get('models') or [
                            entry['model_id'] for entry in message_ids
                        ]
                        chat_fields = {'models': selected_chat_models}
                        if metadata.get('files') is not None:
                            chat_fields['files'] = metadata['files']
                        await Chats.update_chat_by_id(chat_id, chat_fields, touch=False)
                        await Chats.update_chat_variables_by_id(chat_id, chat_variables)
                    else:
                        tasks = {
                            key: value
                            for key, value in (tasks or {}).items()
                            if key not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                        } or None

                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        await Chats.insert_chat_files(
                            chat_id,
                            user_message.get('id'),
                            [file.get('id') for file in user_message_files if file.get('type') == 'file'],
                            user.id,
                        )

        request.state.metadata = metadata
        form_data['metadata'] = metadata

    except HTTPException:
        raise
    except Exception as e:
        log.warning(f'Error processing chat metadata: {e}')
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    async def process_chat(request, form_data, user, metadata, model, tasks=None):
        error_detail = None
        try:
            try:
                if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                    async with Chats.edit_message_output(metadata['chat_id'], metadata['message_id']) as message:
                        if message is not None:
                            response_meta = dict(message.get('meta') or {})
                            # Continuations retain the original start, including approval pauses.
                            # A historical response without a recorded start remains unknown.
                            if not metadata.get('assistant_message_id'):
                                response_meta['response_started_at'] = time.time()
                            response_meta.pop('response_ended_at', None)
                            message['meta'] = response_meta
                            message['done'] = False
                if not metadata.get('direct'):
                    target = (
                        model_info
                        if form_data['model'] == model_id
                        else await Models.get_model_by_id(form_data['model'])
                    )
                    controls = target.params.model_dump().get('model_controls', {}) if target else {}
                    form_data['params'] = apply_model_controls(
                        copy.deepcopy(form_data.get('params') or {}),
                        controls,
                        model_controls.get(form_data['model'], {}),
                    )
                ctx = None
                # Saved chats load the message after approved tool calls run, so their results are kept
                if metadata.get('assistant_message_id') and not is_saved_chat_id(metadata.get('chat_id')):
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, [])
                form_data, metadata, events, paused = await process_chat_payload(
                    request, form_data, user, metadata, model
                )
                if paused:
                    return {'status': True, 'chat_id': metadata.get('chat_id'), 'paused': True}

                if metadata.get('resource_aware_files') and is_saved_chat_id(metadata.get('chat_id')):
                    from weai.documents.document_analysis_tasks import queue_chat_analysis

                    user_content = (metadata.get('user_message') or {}).get('content')
                    if not isinstance(user_content, str):
                        user_content = ''
                    analysis = await queue_chat_analysis(metadata, user, user_content, request, model)
                    if analysis:
                        if 'content' in analysis:
                            await Chats.upsert_message_to_chat_by_id_and_message_id(
                                metadata['chat_id'], metadata['message_id'],
                                {'content': analysis['content'], 'output': [], 'done': True},
                            )
                        emitter = await get_event_emitter(metadata, update_db=False)
                        if emitter and not analysis.get('skip_event'):
                            if metadata.get('agent_turn_id'):
                                from weai.agent_runtime.runtime import AgentRuntime

                                emitter = AgentRuntime.configured().wrap_event_emitter(
                                    metadata['agent_turn_id'], emitter, message_id=metadata['message_id'],
                                    run_attempt=metadata.get('agent_turn_attempt', 0),
                                )
                            await emitter({'type': 'chat:document-analysis', 'data': analysis})
                        return {'status': True, 'document_analysis': analysis.get('analysis')}

                if metadata.get('resource_execution_requested'):
                    from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline

                    if not ResourceRequestPipeline.consume_model_call(metadata):
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail='Resource task execution budget is exhausted. Narrow the request and try again.',
                        )

                response = await chat_completion_handler(request, form_data, user)

                if isinstance(response, Response) and response.status_code >= 400:
                    error_detail = get_response_error_detail(response)
                    if metadata.get('session_id') and metadata.get('chat_id'):
                        return None
                    return response

                if ctx is None:
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, events)
                else:
                    ctx.update(form_data=form_data, metadata=metadata, events=events)

                return await process_chat_response(response, ctx)
            except asyncio.CancelledError:
                log.info('Chat processing was cancelled')
                try:

                    async def emit_cancel_event():
                        if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                            async with Chats.edit_message_output(
                                metadata['chat_id'], metadata['message_id']
                            ) as message:
                                if message is not None:
                                    response_meta = dict(message.get('meta') or {})
                                    response_meta.setdefault('response_ended_at', time.time())
                                    message['meta'] = response_meta
                                    message['done'] = True
                        event_emitter = await get_event_emitter(metadata)
                        if event_emitter:
                            await event_emitter({'type': 'chat:tasks:cancel'})

                    await asyncio.shield(emit_cancel_event())
                except Exception:
                    pass
                raise  # re-raise to ensure proper task cancellation handling
            except Exception as e:
                error_detail = e.detail if isinstance(e, HTTPException) else str(e)
                log.exception('Exception during process_chat: %s', error_detail)
                if metadata.get('agent_turn_id'):
                    metadata['agent_error'] = {
                        'code': 'chat_processing_failed',
                        'message': str(error_detail)[:2000],
                    }
                if not (metadata.get('session_id') and metadata.get('chat_id')):
                    raise
            finally:
                if error_detail is not None:
                    if metadata.get('agent_turn_id') and not metadata.get('agent_error'):
                        metadata['agent_error'] = {
                            'code': 'chat_response_error',
                            'message': str(error_detail)[:2000],
                        }
                    log.exception('Error processing chat payload: %s', error_detail)
                    if metadata.get('chat_id') and metadata.get('message_id'):
                        if is_saved_chat_id(metadata['chat_id']):
                            try:
                                await Chats.upsert_message_to_chat_by_id_and_message_id(
                                    metadata['chat_id'],
                                    metadata['message_id'],
                                    {
                                        'parentId': metadata.get('user_message_id'),
                                        'error': {'content': error_detail},
                                        'done': True,
                                        'meta': {'response_ended_at': time.time()},
                                    },
                                )
                            except Exception:
                                log.exception('Failed to save chat error')

                        try:
                            event_emitter = await get_event_emitter(metadata)
                            if event_emitter:
                                await event_emitter(
                                    {
                                        'type': 'chat:message:error',
                                        'data': {'error': {'content': error_detail}, 'done': True},
                                    }
                                )
                        except Exception:
                            log.exception('Failed to emit chat error')

                        try:
                            await publish_chat_failed_event(request, user, metadata, str(error_detail))
                        except Exception:
                            log.exception('Failed to publish chat failed event')
        finally:
            # Clean up MCP clients.  Each client is isolated so one
            # failure doesn't skip the rest.
            #
            # MCPClient.disconnect() suppresses known transport teardown errors
            # while still propagating real task cancellation.
            try:
                if mcp_clients := metadata.get('mcp_clients'):
                    for client in reversed(list(mcp_clients.values())):
                        try:
                            await client.disconnect()
                        except BaseException as e:
                            log.debug('Error disconnecting MCP client: %s', e)
            except BaseException as e:
                log.debug('Error cleaning up MCP clients: %s', e)

            # Deregister this task, then emit chat:active=false if no others remain
            try:
                chat_id = metadata.get('chat_id')
                task_id = metadata.get('task_id')
                if chat_id and task_id:
                    await cleanup_task(request.app.state.redis, task_id, chat_id)
                    if not await has_active_tasks(request.app.state.redis, chat_id):
                        event_emitter = await get_event_emitter(metadata, update_db=False)
                        if event_emitter:
                            try:
                                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(
                                    chat_id, user.id
                                )
                                await asyncio.shield(
                                    event_emitter(
                                        {
                                            'type': 'chat:active',
                                            'data': {'active': False, 'folder_id': folder_id},
                                        }
                                    )
                                )
                            except asyncio.CancelledError:
                                pass
            except Exception:
                pass

            try:
                chat_id = metadata.get('chat_id')
                if (
                    chat_id
                    and getattr(request.state, 'internal', False) is not True
                    and not await has_active_tasks(request.app.state.redis, chat_id)
                ):
                    from weai.utils.subagents import process_pending_internal_messages

                    await process_pending_internal_messages(
                        request,
                        chat_id,
                        user.id,
                        {
                            'model_id': metadata.get('model_id') or form_data.get('model'),
                            'session_id': metadata.get('session_id'),
                            'tool_ids': metadata.get('tool_ids') or [],
                            'skill_ids': metadata.get('skill_ids') or [],
                            'chat_context': metadata.get('chat_context'),
                            'filter_ids': metadata.get('filter_ids') or [],
                            'terminal_id': metadata.get('terminal_id'),
                            'features': metadata.get('features') or {},
                            'variables': metadata.get('variables') or {},
                        },
                    )
            except Exception:
                log.exception('Failed to process pending internal messages for chat %s', metadata.get('chat_id'))

    # Fan out: one task per model
    if metadata.get('session_id') and metadata.get('chat_id'):
        chat_tasks = {}
        subagent_results = []
        is_internal = getattr(request.state, 'internal', False) is True
        chat_id = metadata['chat_id']

        for idx, entry in enumerate(message_ids):
            target_model_id = entry['model_id']
            assistant_message_id = entry['message_id']
            if not assistant_message_id:
                continue

            if fallback_model is not None and target_model_id == model_id:
                target_model_id = fallback_model['id']

            # Per-model metadata: own message_id + model
            per_model_metadata = {
                **metadata,
                'chat_context': copy.deepcopy(metadata['chat_context']),
                'message_id': assistant_message_id,
                'task_id': str(uuid4()),
            }

            if is_saved_chat_id(chat_id):
                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    chat_id, assistant_message_id, {'meta': {'task_id': per_model_metadata['task_id']}}, touch=False
                )

            # Per-model form_data: own model
            model_form_data = {
                **form_data,
                'model': target_model_id,
                'metadata': per_model_metadata,
            }

            # Resolve the model object for this specific model
            resolved_model = (
                virtual_model(normalize_group_id(target_model_id)) if is_tier_group(target_model_id)
                else request.app.state.MODELS.get(target_model_id, model)
            )

            # Only the first model runs chat-level background tasks;
            # subsequent models only run follow-ups.
            model_tasks = (
                tasks
                if idx == 0
                else {
                    k: v for k, v in (tasks or {}).items() if k not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                }
                or None
            )

            async def execute_agent_turn(
                *,
                turn_form_data=model_form_data,
                turn_metadata=per_model_metadata,
                turn_model=resolved_model,
                turn_tasks=model_tasks,
                turn_message_id=assistant_message_id,
                turn_model_id=target_model_id,
            ):
                from weai.agent_runtime.runtime import AgentRuntime

                internal_turn = turn_metadata.get('internal') is True
                runtime_chat_id = None if internal_turn else turn_metadata.get('chat_id')
                agent_runtime = AgentRuntime.configured()
                try:
                    run_result = await agent_runtime.run_chat_turn(
                        owner_id=user.id,
                        chat_id=runtime_chat_id,
                        chat_message_id=turn_message_id,
                        user_message_id=turn_metadata.get('user_message_id'),
                        model_id=turn_model_id,
                        request_payload=turn_form_data,
                        metadata=turn_metadata,
                        parent_session_id=(
                            turn_metadata.get('parent_agent_session_id')
                            or (turn_metadata.get('agent_session_id') if internal_turn else None)
                        ),
                        handler=lambda: process_chat(
                            request, turn_form_data, user, turn_metadata, turn_model, turn_tasks
                        ),
                    )
                    if (
                        turn_metadata.get('resource_pending_wait')
                        and is_saved_chat_id(runtime_chat_id)
                        and turn_message_id
                    ):
                        from weai.documents.resource_wait_watcher import schedule_resource_wait_watcher

                        schedule_resource_wait_watcher(
                            request.app,
                            chat_id=runtime_chat_id,
                            message_id=turn_message_id,
                            owner_id=user.id,
                            session_id=turn_metadata.get('session_id'),
                            pending_wait=turn_metadata['resource_pending_wait'],
                        )
                    return run_result
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    detail = error.detail if isinstance(error, HTTPException) else str(error)
                    message = str(detail)[:2000]
                    error_data = turn_metadata.get('agent_error') or {
                        'code': 'agent_run_start_failed',
                        'message': message,
                    }

                    # Setup failures can happen after HTTP 200 but before the
                    # chat handler starts. Persist a terminal runtime event when
                    # a run exists, and always finish the assistant message.
                    run_id = turn_metadata.get('agent_turn_id')
                    session_id = turn_metadata.get('agent_session_id')
                    if run_id:
                        try:
                            await agent_runtime._fail_turn(
                                run_id, error_data, run_attempt=turn_metadata.get('agent_turn_attempt')
                            )
                            current = await agent_runtime.repository.get_turn(run_id)
                            if current and session_id:
                                await agent_runtime._update_task_status(
                                    session_id, user.id, run_id, current.status,
                                    run_attempt=turn_metadata.get('agent_turn_attempt'),
                                )
                        except Exception:
                            log.exception('Could not persist terminal state for agent run %s', run_id)

                    if not turn_metadata.get('agent_error'):
                        turn_metadata['agent_error'] = error_data
                        chat_id = turn_metadata.get('chat_id')
                        if is_saved_chat_id(chat_id) and turn_message_id:
                            try:
                                await Chats.upsert_message_to_chat_by_id_and_message_id(
                                    chat_id,
                                    turn_message_id,
                                    {
                                        'parentId': turn_metadata.get('user_message_id'),
                                        'error': {'content': message},
                                        'done': True,
                                        'meta': {'response_ended_at': time.time()},
                                    },
                                )
                            except Exception:
                                log.exception('Could not persist failed assistant message %s', turn_message_id)
                        try:
                            event_emitter = await get_event_emitter(turn_metadata)
                            if event_emitter:
                                await event_emitter(
                                    {
                                        'type': 'chat:message:error',
                                        'data': {'error': {'content': message}, 'done': True},
                                    }
                                )
                        except Exception:
                            log.exception('Could not emit terminal chat error for task %s', turn_metadata.get('task_id'))
                        try:
                            await publish_chat_failed_event(request, user, turn_metadata, message)
                        except Exception:
                            log.exception('Could not publish chat failure for task %s', turn_metadata.get('task_id'))

                    log.exception('Agent run failed after chat request acceptance')
                    return {'status': False, 'chat_id': turn_metadata.get('chat_id'), 'error': error_data}

            process = execute_agent_turn()
            if is_internal:
                subagent_results.append(await process)
                continue

            task_id, task = await create_task(
                request.app.state.redis,
                process,
                id=chat_id,
                task_id=per_model_metadata['task_id'],
            )
            chat_tasks[task_id] = task

        if is_internal:
            return {
                'status': True,
                'task_ids': [],
                'chat_id': chat_id,
                'results': subagent_results,
            }

        # Emit chat:active=true
        if chat_tasks:
            event_emitter = await get_event_emitter(
                {**metadata, 'message_id': message_ids[0]['message_id']},
                update_db=False,
            )
            if event_emitter:
                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, user.id)
                await event_emitter({'type': 'chat:active', 'data': {'active': True, 'folder_id': folder_id}})

        # Automation chat runs must finish before their caller records success.
        if metadata.get('automation_id') and is_saved_chat_id(chat_id):
            await asyncio.gather(*chat_tasks.values())

        return {
            'status': True,
            'task_ids': list(chat_tasks),
            'chat_id': chat_id,
        }
    else:
        # Legacy/direct: single model, synchronous
        metadata['message_id'] = message_ids[0]['message_id']
        try:
            from weai.agent_runtime.runtime import AgentRuntime

            internal_turn = metadata.get('internal') is True
            result = await AgentRuntime.configured().run_chat_turn(
                owner_id=user.id,
                chat_id=None if internal_turn else metadata.get('chat_id'),
                chat_message_id=metadata.get('message_id'),
                user_message_id=metadata.get('user_message_id'),
                model_id=form_data.get('model'),
                request_payload=form_data,
                metadata=metadata,
                parent_session_id=(
                    metadata.get('parent_agent_session_id')
                    or (metadata.get('agent_session_id') if internal_turn else None)
                ),
                handler=lambda: process_chat(request, form_data, user, metadata, model, tasks),
            )
            if result is None and metadata.get('chat_id') and not internal_turn:
                return {
                    'status': True,
                    'task_ids': [],
                    'chat_id': metadata['chat_id'],
                    'sync_fallback': True,
                }
            return result
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@app.get('/api/v1/agent/turns/{turn_id}/events')
async def get_agent_turn_events(
    turn_id: str,
    after_sequence: int = 0,
    limit: int = 200,
    user=Depends(get_verified_user),
):
    """Replay durable lifecycle events for a turn owned by the authenticated user."""
    from weai.agent_runtime.runtime import AgentRuntime

    repository = AgentRuntime.configured().repository
    turn = await repository.get_owned_turn(turn_id, owner_id=user.id)
    if turn is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    page = await AgentRuntime.configured().stream(
        turn_id, owner_id=user.id, after_sequence=after_sequence, limit=limit
    )
    events = page['events']
    return {
        'turn_id': turn_id,
        'status': turn.status,
        'first_available_sequence': page['first_available_sequence'],
        'latest_sequence': page['latest_sequence'],
        'next_after_sequence': page['next_after_sequence'],
        'has_more': page['has_more'],
        'gap_detected': page['gap_detected'],
        'snapshot_required': page['snapshot_required'],
        'snapshot': page.get('snapshot'),
        'events': [
            {
                'id': event.id,
                'sequence': event.sequence,
                'type': event.event_type,
                'payload': event.payload,
                'created_at': event.created_at.isoformat(),
                'published_at': event.published_at.isoformat() if event.published_at else None,
            }
            for event in events
        ],
    }


@app.get('/api/v1/agent/turns/{turn_id}')
async def get_agent_turn_status(turn_id: str, user=Depends(get_verified_user)):
    from weai.agent_runtime.runtime import AgentRuntime

    return await AgentRuntime.configured().get_status(turn_id, owner_id=user.id)


@app.post('/api/v1/agent/turns/{turn_id}/cancel')
async def cancel_agent_turn(turn_id: str, user=Depends(get_verified_user)):
    from weai.agent_runtime.runtime import AgentRuntime

    return await AgentRuntime.configured().cancel(turn_id, owner_id=user.id)


# Alias for chat_completion (Legacy)
generate_chat_completions = chat_completion
generate_chat_completion = chat_completion


@app.post('/api/v1/chats/{id}/messages/{message_id}/resolve')
async def resolve_chat_message_tool_call(
    request: Request,
    id: str,
    message_id: str,
    form_data: ResolveToolCallForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    resolution = await resolve_tool_call_output(id, message_id, form_data, user, db=db)
    if form_data.action in {'approve', 'reject'}:
        from weai.agent_runtime.runtime import AgentRuntime

        runtime = AgentRuntime.configured()
        session = await runtime.repository.get_session_for_chat(id, owner_id=user.id)
        if session is None:
            raise HTTPException(status_code=409, detail='No durable agent run exists for this approval.')
        turn = await runtime.repository.find_resumable_turn(session.id, message_id)
        call = next(
            (
                item
                for item in resolution.get('output', [])
                if item.get('type') == 'function_call'
                and (item.get('call_id') or item.get('id')) == form_data.call_id
            ),
            None,
        )
        if turn and call:
            raw_arguments = call.get('arguments', {})
            try:
                arguments = JSONCodec.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
            except Exception:
                arguments = None
            if isinstance(arguments, dict):
                await runtime.record_tool_approval(
                    turn.id,
                    owner_id=user.id,
                    call_id=form_data.call_id,
                    tool_name=str(call.get('name') or 'unknown'),
                    arguments=arguments,
                    decision='approved' if form_data.action == 'approve' else 'rejected',
                    approved_by=user.id,
                )
    if resolution['resume'] is None:
        return {'status': True, 'chat_id': id, 'message_id': message_id, 'task_ids': []}
    request.state.tool_approval_resume = (id, message_id, resolution['resume'])
    try:
        payload = await build_tool_approval_resume_payload(id, message_id, chat=resolution['chat'])
        result = await chat_completion(request, payload, user)
    finally:
        del request.state.tool_approval_resume
    return {
        'status': True,
        'chat_id': id,
        'message_id': message_id,
        **(result if isinstance(result, dict) else {}),
    }


# Expose as app.state so internal callers (e.g. automations) can
# use the full pipeline without importing from main.py (avoids circular deps).
app.state.CHAT_COMPLETION_HANDLER = chat_completion


# Anthropic Messages API Compatible Endpoint


from weai.utils.anthropic import (
    convert_anthropic_payload_to_chat_completions,
    convert_chat_completions_response_to_anthropic,
    convert_chat_completions_stream_to_anthropic,
    is_anthropic_messages_passthrough,
)


@app.post('/api/message/count_tokens')
@app.post('/api/v1/messages/count_tokens')  # Anthropic Messages token-count endpoint
async def count_message_tokens(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    return {'input_tokens': await openai.count_anthropic_tokens(request, form_data, user)}


async def passthrough_anthropic_messages(request: Request, form_data: dict, user) -> Response | dict:
    requested_model, payload, url, key, headers, cookies = await openai.get_anthropic_request_target(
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
    wire_body = prepared_request.wire_body
    payload_metrics = prepared_request.metrics
    log.info(
        'Anthropic provider request size: model=%s messages=%d serialized_chars=%d',
        requested_model, payload_metrics['message_count'], payload_metrics['serialized_chars'],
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
                headers=openai._clean_proxy_headers(response.headers),
            )

        try:
            response_data = await response.json()
        except Exception:
            response_data = await response.text()

        if response.status >= 400:
            await openai.publish_model_provider_request_failed(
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


@app.post('/api/message')
@app.post('/api/v1/messages')  # Anthropic Messages API compatible endpoint
async def generate_messages(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    """
    Anthropic Messages API compatible endpoint.

    Accepts the Anthropic Messages API format, converts internally to OpenAI
    Chat Completions format, routes through the existing chat completion
    pipeline, then converts the response back to Anthropic Messages format.

    Supports both streaming and non-streaming requests.
    All models configured in WeAI are accessible via this endpoint.

    Authentication: Supports both standard Authorization header and
    Anthropic's x-api-key header (via middleware translation).
    """
    requested_model = form_data.get('model', '')
    request.state.model_id = requested_model
    input_tokens = None
    try:
        input_tokens = await openai.count_anthropic_tokens(request, form_data, user)
    except Exception:
        # Counting must not turn a compatible generation request into an outage.
        log.warning('Unable to count Anthropic input tokens for model %s', requested_model, exc_info=True)

    model_id = requested_model
    model_info = await Models.get_model_by_id(model_id)
    if model_info and model_info.base_model_id:
        model_id = model_info.base_model_id

    passthrough_params = []
    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await openai.get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS
    model = models.get(model_id)
    if model:
        url, _, api_config = await openai.get_openai_connection(model['urlIdx'])
        if is_anthropic_messages_passthrough(url, api_config):
            return await passthrough_anthropic_messages(request, form_data, user)
        passthrough_params = api_config.get('passthrough_params') or []

    # Translate Anthropic into OpenAI before sending it through the house plumbing.
    openai_payload = convert_anthropic_payload_to_chat_completions(form_data, passthrough_params)

    # Route through the existing chat_completion handler
    response = await chat_completion(request, openai_payload, user)

    # Translate back to Anthropic; the caller ordered that dialect.
    if isinstance(response, StreamingResponse):
        # Streaming response: wrap the generator to convert SSE format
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
        # Passthrough for error responses (JSONResponse, PlainTextResponse, etc.)
        return response


async def verify_chat_ownership(chat_id: str | None, user) -> None:
    """Temporary chats are per-socket and unsaved, so they have no owner to check."""
    if not chat_id or is_temporary_chat_id(chat_id):
        return

    # Channel messages need the membership and write-access gate that only /api/chat/completions has.
    if chat_id.startswith('channel:'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Channel chats are not supported on this endpoint',
        )

    if not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS) and not await Chats.is_chat_owner(chat_id, user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


@app.post('/api/chat/completed')
async def chat_completed(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """Deprecated: outlet filters now run inline during chat completion.
    Kept for backward compatibility with external integrations."""
    await verify_chat_ownership(form_data.get('chat_id'), user)

    await authorize_model(user, form_data.get('model'))
    try:
        model_item = form_data.pop('model_item', {})

        if model_item.get('direct', False):
            await _set_direct_model(request, model_item, user)

        return await chat_completed_handler(request, form_data, user)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@app.post('/api/chat/actions/{action_id}')
async def chat_action(request: Request, action_id: str, form_data: dict, user=Depends(get_verified_user)):
    await verify_chat_ownership(form_data.get('chat_id'), user)

    await authorize_model(user, form_data.get('model'))
    try:
        model_item = form_data.pop('model_item', {})

        if model_item.get('direct', False):
            await _set_direct_model(request, model_item, user)

        return await chat_action_handler(request, action_id, form_data, user)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


# Config Endpoints


@app.get('/api/config')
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
        'name': app.state.WEAI_NAME,
        'version': VERSION,
        'default_locale': str(DEFAULT_LOCALE),
        'google_drive': {
            'client_id': os.getenv('GOOGLE_WORKSPACE_CLIENT_ID') or config.get('oauth.google.client_id') or '',
            'api_key': config.get('google_drive.api_key') or GOOGLE_DRIVE_API_KEY,
            'app_id': config.get('google_drive.app_id') or GOOGLE_DRIVE_APP_ID,
        },
        'i18n': config.get('ui.i18n') or {},
        'oauth': {
            # Hide providers (and thus the login buttons / auto-redirect) when OAuth
            # is disabled, without clearing the admin's provider configuration.
            'providers': (
                {name: provider.get('name', name) for name, provider in OAUTH_PROVIDERS.items()}
                if config.get('oauth.enable', True)
                else {}
            ),
            'auto_redirect': config.get('oauth.auto_redirect'),
        },
        'features': {
            'slim': USE_SLIM,
            # Public: required by login/signup page pre-auth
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
            # Authenticated: only consumed by logged-in frontend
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
                ) if user.role == 'admin' else '',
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


class EventWebhookForm(BaseModel):
    name: str | None = None
    url: str
    enabled: bool = True
    events: list[str] | None = None
    targets: list[dict[str, str]] | None = None


class EventWebhookUpdateForm(BaseModel):
    name: str | None = None
    url: str | None = None
    enabled: bool | None = None
    events: list[str] | None = None
    targets: list[dict[str, str]] | None = None


@app.get('/api/events')
async def get_event_catalog(user=Depends(get_admin_user)):
    return {
        'schema': VERSION,
        'events': get_event_catalog_items(),
    }


@app.get('/api/events/webhooks')
async def get_event_webhooks_api(user=Depends(get_admin_user)):
    return await get_event_webhooks()


@app.post('/api/events/webhooks')
async def create_event_webhook(request: Request, form_data: EventWebhookForm, user=Depends(get_admin_user)):
    try:
        webhook = await upsert_event_webhook(
            {
                'name': form_data.name,
                'url': form_data.url,
                'enabled': form_data.enabled,
                'events': form_data.events,
                'targets': form_data.targets,
            }
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook['id'],
        subject_type='config',
        data={
            'action': 'created',
            'enabled': webhook.get('enabled'),
            'events': webhook.get('events'),
            'targets': webhook.get('targets'),
        },
    )
    return webhook


@app.put('/api/events/webhooks/{webhook_id}')
async def update_event_webhook(
    request: Request, webhook_id: str, form_data: EventWebhookUpdateForm, user=Depends(get_admin_user)
):
    webhooks = await get_event_webhooks()
    existing = next((webhook for webhook in webhooks if webhook.get('id') == webhook_id), None)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Webhook not found')

    try:
        webhook = await upsert_event_webhook(
            {
                **existing,
                **form_data.model_dump(exclude_unset=True),
                'id': webhook_id,
            }
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook_id,
        subject_type='config',
        data={
            'action': 'updated',
            'enabled': webhook.get('enabled'),
            'events': webhook.get('events'),
            'targets': webhook.get('targets'),
        },
    )
    return webhook


@app.delete('/api/events/webhooks/{webhook_id}')
async def delete_event_webhook_api(request: Request, webhook_id: str, user=Depends(get_admin_user)):
    deleted = await delete_event_webhook(webhook_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Webhook not found')

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook_id,
        subject_type='config',
        data={'action': 'deleted'},
    )
    return {'status': True}


@app.get('/api/version')
async def get_app_version():
    return {
        'version': VERSION,
        'deployment_id': DEPLOYMENT_ID,
    }


@app.get('/api/version/updates')
async def get_app_latest_release_version(user=Depends(get_verified_user)):
    return {'current': VERSION, 'latest': VERSION}


@app.get('/api/changelog')
async def get_app_changelog():
    return local_changelog()


@app.get('/api/usage')
async def get_current_usage(user=Depends(get_verified_user)):
    """
    Get current usage statistics for WeAI.
    This is an experimental endpoint and subject to change.
    """
    try:
        # If public visibility is disabled, only allow admins to access this endpoint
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


# OAuth login & callback


try:
    if ENABLE_STAR_SESSIONS_MIDDLEWARE:
        redis_session_store = RedisStore(
            url=REDIS_URL,
            prefix=(f'{REDIS_KEY_PREFIX}:session:' if REDIS_KEY_PREFIX else 'session:'),
        )

        app.add_middleware(SessionAutoloadMiddleware)
        app.add_middleware(
            StarSessionsMiddleware,
            store=redis_session_store,
            cookie_name='owui-session',
            cookie_same_site=WEAI_SESSION_COOKIE_SAME_SITE,
            cookie_https_only=WEAI_SESSION_COOKIE_SECURE,
        )
        log.info('Using Redis for session')
    else:
        raise ValueError('No Redis URL provided')
except Exception as e:
    app.add_middleware(
        SessionMiddleware,
        secret_key=WEAI_SECRET_KEY,
        session_cookie='owui-session',
        same_site=WEAI_SESSION_COOKIE_SAME_SITE,
        https_only=WEAI_SESSION_COOKIE_SECURE,
    )


async def register_client(request, client_id: str) -> bool:
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    server_type, server_id = client_id.split(':', 1)

    connection = None
    connection_idx = None

    tool_server_connections = await Config.get('tool_server.connections', []) or []
    for idx, conn in enumerate(tool_server_connections):
        if conn.get('type', 'openapi') == server_type:
            info = conn.get('info') or {}
            if info.get('id') == server_id:
                connection = conn
                connection_idx = idx
                break

    if connection is None or connection_idx is None:
        log.warning(f'Unable to locate MCP tool server configuration for client {client_id} during re-registration')
        return False

    server_url = connection.get('url')
    auth_type = connection.get('auth_type', 'none')
    oauth_scope = (connection.get('info') or {}).get('oauth_scope') or (connection.get('config') or {}).get(
        'oauth_scope'
    )
    oauth_server_key = (connection.get('config') or {}).get('oauth_server_key')

    try:
        if auth_type == 'oauth_2.1_static':
            # Static credentials: rebuild from admin-provided credentials + fresh metadata
            info = connection.get('info') or {}
            oauth_client_id = info.get('oauth_client_id') or ''
            oauth_client_secret = info.get('oauth_client_secret') or ''
            if not oauth_client_id or not oauth_client_secret:
                # Fall back to blob for backward compatibility
                existing_client_info = info.get('oauth_client_info', '')
                if not existing_client_info:
                    log.error(f'No stored OAuth client info for static client {client_id}')
                    return False
                existing_data = decrypt_data(existing_client_info)
                oauth_client_id = oauth_client_id or existing_data.get('client_id', '')
                oauth_client_secret = oauth_client_secret or existing_data.get('client_secret', '')
            oauth_client_info = await get_oauth_client_info_with_static_credentials(
                request,
                client_id,
                server_url,
                oauth_client_id=oauth_client_id,
                oauth_client_secret=oauth_client_secret,
                oauth_scope=oauth_scope,
            )
        else:
            oauth_client_info = await get_oauth_client_info_with_dynamic_client_registration(
                request,
                client_id,
                server_url,
                oauth_server_key,
                oauth_scope=oauth_scope,
            )
    except InvalidToken:
        log.error(
            'OAuth client re-registration failed for %s: InvalidToken. '
            'Stored OAuth client data is invalid; reconnect this tool server.',
            client_id,
        )
        return False
    except Exception as e:
        log.error(
            'OAuth client re-registration failed for %s: %s',
            client_id,
            f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
        )
        return False

    try:
        connections = await Config.get('tool_server.connections', []) or []
        connections[connection_idx] = {
            **connection,
            'info': {
                **(connection.get('info') or {}),
                'oauth_client_info': encrypt_data(oauth_client_info.model_dump(mode='json')),
            },
        }
        await Config.upsert({'tool_server.connections': connections})
    except Exception as e:
        log.error(f'Failed to persist updated OAuth client info for tool server {client_id}: {e}')
        return False

    oauth_client_manager.remove_client(client_id)
    oauth_client_info = OAuthClientInformationFull(
        **apply_connection_oauth_options(connection, oauth_client_info.model_dump(mode='json'))
    )
    oauth_client_manager.add_client(client_id, oauth_client_info)
    log.info('Re-registered OAuth client %s for tool server', client_id)
    return True


@app.get('/oauth/clients/{client_id}/authorize')
async def oauth_client_authorize(
    client_id: str,
    request: Request,
    response: Response,
    user=Depends(get_verified_user),
):
    # ensure_valid_client_registration
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    if client_id == WORKSPACE_PROVIDER:
        raise HTTPException(status_code=404)
    if await configured_official_connection(client_id):
        from weai.integrations.google_workspace import get_google_workspace_service

        return await get_google_workspace_service().begin_authorization(
            request, user, return_to=request.query_params.get('return_to'),
        )
    client = await oauth_client_manager.get_client(client_id)
    client_info = await oauth_client_manager.get_client_info(client_id)
    if client is None or client_info is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    if not await oauth_client_manager._preflight_authorization_url(client, client_info):
        log.info(
            'Detected invalid OAuth client %s; attempting re-registration',
            client_id,
        )

        registered = await register_client(request, client_id)
        if not registered:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='Failed to re-register OAuth client',
            )

        client = await oauth_client_manager.get_client(client_id)
        client_info = await oauth_client_manager.get_client_info(client_id)
        if client is None or client_info is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client unavailable after re-registration',
            )

        if not await oauth_client_manager._preflight_authorization_url(client, client_info):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client registration is still invalid after re-registration',
            )

    return await oauth_client_manager.handle_authorize(request, client_id=client_id, user_id=user.id)


@app.get('/oauth/clients/{client_id}/callback')
async def oauth_client_callback(
    client_id: str,
    request: Request,
    response: Response,
):
    if client_id == WORKSPACE_PROVIDER:
        raise HTTPException(status_code=404)
    # Picker also uses this registered callback when MCP tools are disabled.
    is_workspace_state = request.query_params.get('state', '').startswith('gw1.')
    if (client_id == 'mcp:google-drive' and is_workspace_state) or await configured_official_connection(client_id):
        from weai.integrations.google_workspace import get_google_workspace_service

        return await get_google_workspace_service().complete_authorization(request)
    if is_workspace_state:
        raise HTTPException(status_code=400, detail='Invalid Google Workspace callback')
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    return await oauth_client_manager.handle_callback(
        request,
        client_id=client_id,
        response=response,
    )


@app.get('/oauth/{provider}/login')
async def oauth_login(provider: str, request: Request):
    return await oauth_manager.handle_login(request, provider)


@app.get('/oauth/{provider}/login/callback')
@app.get('/oauth/{provider}/callback')  # Legacy endpoint
async def oauth_login_callback(
    provider: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_async_session),
):
    """Handle the OAuth provider callback.

    Resolution order:
    1. Match by subject ID bound to the provider.
    2. If ``OAUTH_MERGE_ACCOUNTS_BY_EMAIL`` is enabled, match by email
       (note: some providers do not verify email addresses).
    3. If no match and ``ENABLE_OAUTH_SIGNUP`` is enabled, create a new user
       (fails if the email is already registered).
    """
    return await oauth_manager.handle_callback(request, provider, response, db=db)


# OIDC Back-Channel Logout


@app.post('/oauth/backchannel-logout')
async def oauth_backchannel_logout(
    request: Request,
    db: AsyncSession = Depends(get_async_session),
):
    if not ENABLE_OAUTH_BACKCHANNEL_LOGOUT:
        raise HTTPException(status_code=404)
    return await oauth_manager.handle_backchannel_logout(request, db=db)


@app.get('/manifest.json')
async def get_manifest_json():
    external_pwa_manifest_url = getattr(app.state, 'EXTERNAL_PWA_MANIFEST_URL', None)
    if external_pwa_manifest_url:
        session = await get_session()
        async with session.get(
            external_pwa_manifest_url,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        ) as r:
            r.raise_for_status()
            return await r.json()
    else:
        return {
            'name': app.state.WEAI_NAME,
            'short_name': app.state.WEAI_NAME,
            'description': f'{app.state.WEAI_NAME} is an open, extensible, user-friendly interface for AI that adapts to your workflow.',
            'start_url': '/',
            'display': 'standalone',
            'background_color': '#343541',
            'icons': [
                {
                    'src': '/static/android-chrome-192x192.png',
                    'type': 'image/png',
                    'sizes': '192x192',
                    'purpose': 'any',
                },
                {
                    'src': '/static/logo.png',
                    'type': 'image/png',
                    'sizes': '512x512',
                    'purpose': 'any',
                },
                {
                    'src': '/static/logo.png',
                    'type': 'image/png',
                    'sizes': '512x512',
                    'purpose': 'maskable',
                },
            ],
            'share_target': {
                'action': '/',
                'method': 'GET',
                'params': {'text': 'shared'},
            },
        }


@app.get('/opensearch.xml')
async def get_opensearch_xml():
    weai_url = await Config.get('weai.url')
    xml_content = rf"""
    <OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/" xmlns:moz="http://www.mozilla.org/2006/browser/search/">
    <ShortName>{app.state.WEAI_NAME}</ShortName>
    <Description>Search {app.state.WEAI_NAME}</Description>
    <InputEncoding>UTF-8</InputEncoding>
    <Image width="16" height="16" type="image/x-icon">{weai_url}/static/favicon.png</Image>
    <Url type="text/html" method="get" template="{weai_url}/?q={'{searchTerms}'}"/>
    <moz:SearchForm>{weai_url}</moz:SearchForm>
    </OpenSearchDescription>
    """
    return Response(content=xml_content, media_type='application/xml')


def _sync_db_ping() -> None:
    """Verify the database is reachable with a simple SELECT 1.

    Uses a raw connection from the engine pool instead of the thread-local
    ScopedSession.  This is necessary because AppHTTPMiddleware
    deliberately skips healthcheck paths (/health, /ready, /health/db),
    so any ScopedSession opened on a healthcheck worker thread is never
    rolled back or removed.  If the session ever enters an invalid state
    (e.g. after a transient connection error), it stays broken on that
    thread permanently, causing PendingRollbackError on every subsequent
    probe — exactly the failure reported in #24605.

    A raw ``engine.connect()`` context manager obtains a fresh connection
    from the pool, executes the ping, and deterministically returns the
    connection regardless of success or failure.
    """
    with engine.connect() as conn:
        conn.execute(text('SELECT 1'))


async def async_db_ping() -> None:
    await asyncio.to_thread(_sync_db_ping)


@app.get('/health')
async def healthcheck():
    return {'status': True}


@app.get('/ready')
async def readiness_check():
    """
    Returns 200 only when the application is ready to accept traffic.
    """

    # Ensure application startup work has completed
    if not getattr(app.state, 'startup_complete', False):
        log.info('Readiness check failed: startup not complete')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Startup not complete',
        )

    # Check database connectivity
    try:
        await async_db_ping()
    except Exception as e:
        log.warning(f'Readiness check DB ping failed: {e!r}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Database not ready',
        )

    # Check Redis connectivity if configured
    redis = app.state.redis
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


@app.get('/health/db')
async def check_db_health():
    """Verify database connectivity by issuing a lightweight ping."""
    await async_db_ping()
    return {'status': True}


# Static assets & files
# Windows registry entries can override these with text/plain, which breaks module and wasm loading
mimetypes.add_type('text/javascript', '.js')
mimetypes.add_type('text/javascript', '.mjs')
mimetypes.add_type('application/wasm', '.wasm')
# Python before 3.13 only knows .webp from /etc/mime.types, which the Docker image does not ship
mimetypes.add_type('image/webp', '.webp')

# Serve build-time static assets (CSS, JS, images, favicon, etc.)
app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')


@app.get('/cache/{path:path}')
async def serve_cache_file(
    path: str,
    user=Depends(get_verified_user),
):
    """Serve cached files (e.g. tool outputs) with path-traversal protection.

    Only ``image/*``, ``audio/*``, and ``video/*`` MIME types are served inline;
    everything else gets a ``Content-Disposition: attachment`` header to prevent
    XSS from user-generated HTML stored in the cache directory.
    """
    file_path = os.path.abspath(os.path.join(CACHE_DIR, path))
    # trailing os.sep is required: without it, a path resolving to a sibling
    # whose name starts with the cache-dir basename (e.g. cache_backup) passes
    cache_root = os.path.abspath(CACHE_DIR) + os.sep
    if not file_path.startswith(cache_root):
        raise HTTPException(status_code=404, detail='File not found')
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail='File not found')

    mime, _ = mimetypes.guess_type(file_path)
    inline_safe = mime and mime.split('/', 1)[0] in {'image', 'audio', 'video'}
    headers = {'X-Content-Type-Options': 'nosniff'}
    if not inline_safe:
        headers['Content-Disposition'] = f'attachment; filename="{os.path.basename(file_path)}"'
    return FileResponse(file_path, headers=headers)


def swagger_ui_html(*args, **kwargs):
    return get_swagger_ui_html(
        *args,
        **kwargs,
        swagger_js_url='/static/swagger-ui/swagger-ui-bundle.js',
        swagger_css_url='/static/swagger-ui/swagger-ui.css',
        swagger_favicon_url='/static/swagger-ui/favicon.png',
    )


applications.get_swagger_ui_html = swagger_ui_html

if os.path.exists(FRONTEND_BUILD_DIR):
    pyodide_dir = FRONTEND_BUILD_DIR / 'pyodide'
    if os.path.exists(pyodide_dir):
        app.mount('/pyodide', CORSStaticFiles(directory=pyodide_dir), name='pyodide')

    app.mount(
        '/',
        SPAStaticFiles(directory=FRONTEND_BUILD_DIR, html=True),
        name='spa-static-files',
    )
else:
    log.warning(f"Frontend build directory not found at '{FRONTEND_BUILD_DIR}'. Serving API only.")
