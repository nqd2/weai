"""WeAI FastAPI ASGI application entrypoint, middleware stack, and router mounts."""

from __future__ import annotations

import logging
import sys

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette_compress import CompressMiddleware
from starsessions import SessionAutoloadMiddleware
from starsessions import SessionMiddleware as StarSessionsMiddleware
from starsessions.stores.redis import RedisStore

from weai.bootstrap import lifespan as lifespan_bootstrap
from weai.bootstrap import static_spa
from weai.config.webui_chat import CORS_ALLOW_ORIGIN, ENABLE_ADMIN_ANALYTICS
import weai.config.paths_storage as paths_storage
from weai.env import ENV
from weai.env import (
    AUDIT_EXCLUDED_PATHS,
    AUDIT_INCLUDED_PATHS,
    AUDIT_LOG_LEVEL,
    ENABLE_AUDIT_GET_REQUESTS,
    ENABLE_COMPRESSION_MIDDLEWARE,
    ENABLE_OTEL,
    ENABLE_STAR_SESSIONS_MIDDLEWARE,
    EXTERNAL_PWA_MANIFEST_URL,
    GLOBAL_LOG_LEVEL,
    LOG_FORMAT,
    MAX_BODY_LOG_SIZE,
    REDIS_KEY_PREFIX,
    REDIS_URL,
    SAFE_MODE,
    SCIM_TOKEN,
    VERSION,
    WEAI_BUILD_HASH,
    WEAI_SECRET_KEY,
    WEAI_SESSION_COOKIE_SAME_SITE,
    WEAI_SESSION_COOKIE_SECURE,
)
from weai.documents.routes import router as document_router
from weai.internal.db import engine
from weai.model_routing.tier_routes import router as tier_router
from weai.persistence.v2.routers import router as v2_document_router
from weai.releases.release_routes import router as release_router
from weai.routers import (
    agent_turns,
    analytics,
    anthropic_messages,
    app_meta,
    auths,
    chat_completions,
    chat_tasks,
    chats,
    configs,
    events_webhooks,
    files,
    folders,
    groups,
    images,
    knowledge,
    memories,
    mfa,
    models,
    models_runtime,
    notifications,
    oauth_callbacks,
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
import weai.socket.server as _socket_server
import weai.socket.server as _socket_server
from weai.utils import logger
from weai.utils.asgi_middleware import AppHTTPMiddleware, BrowserCORSMiddleware
from weai.utils.audit import AuditLevel, AuditLoggingMiddleware
from weai.utils.auth import get_admin_user
from weai.utils.dev_wire_log import DevJsonWireMiddleware
from weai.utils.json_response import apply_orjson_http_json
from weai.utils.oauth.client_manager import OAuthClientManager
from weai.utils.oauth.sso_manager import OAuthManager
from weai.utils.recurrence import RecurrenceEvaluationTimeout

if SAFE_MODE:
    print('SAFE MODE ENABLED')

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)

if LOG_FORMAT != 'json':
    print(f'WeAI v{VERSION}')
    if WEAI_BUILD_HASH != 'dev-build':
        print(f'Commit: {WEAI_BUILD_HASH}')

# ENABLE_ORJSON: orjson for request-body parsing and JSONResponse bodies;
# response_model routes keep FastAPI's Pydantic fast path either way.
apply_orjson_http_json()

app = FastAPI(
    title='WeAI',
    docs_url='/docs' if ENV == 'dev' else None,
    openapi_url='/openapi.json' if ENV == 'dev' else None,
    redoc_url=None,
    lifespan=lifespan_bootstrap.lifespan,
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

app.state.WEAI_NAME = paths_storage.WEAI_NAME
app.state.EXTERNAL_PWA_MANIFEST_URL = EXTERNAL_PWA_MANIFEST_URL

if ENABLE_OTEL:
    from weai.utils.telemetry.setup import setup as setup_opentelemetry

    setup_opentelemetry(app=app, db_engine=engine)

app.state.OPENAI_MODELS = {}
app.state.TOOL_SERVERS = []
app.state.TERMINAL_SERVERS = []
app.state.SCIM_TOKEN = SCIM_TOKEN
app.state.BASE_MODELS = []
app.state.faster_whisper_model = None
app.state.speech_synthesiser = None
app.state.speech_speaker_embeddings_dataset = None
app.state.MODELS = _socket_server.MODELS
app.state.CHAT_COMPLETION_HANDLER = chat_completions.chat_completion

# Middleware stack (last added runs outermost)
try:
    audit_level = AuditLevel(AUDIT_LOG_LEVEL)
except ValueError as e:
    logger.error(f'Invalid audit level: {AUDIT_LOG_LEVEL}. Error: {e}')
    audit_level = AuditLevel.NONE

# Added before CompressMiddleware so audit sits inside compression and
# captures response bodies before they are compressed.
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
app.add_middleware(AppHTTPMiddleware)

app.add_middleware(
    BrowserCORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGIN,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)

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
except Exception:
    app.add_middleware(
        SessionMiddleware,
        secret_key=WEAI_SECRET_KEY,
        session_cookie='owui-session',
        same_site=WEAI_SESSION_COOKIE_SAME_SITE,
        https_only=WEAI_SESSION_COOKIE_SECURE,
    )

app.mount('/ws', _socket_server.app)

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
app.include_router(tier_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-tiers'])
app.include_router(release_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-release'])
app.include_router(document_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-documents'])
app.include_router(v2_document_router, prefix='/api/v1/agent-runtime', tags=['agent-runtime-documents-v2'])
if ENABLE_ADMIN_ANALYTICS:
    app.include_router(analytics.router, prefix='/api/v1/analytics', tags=['analytics'])
app.include_router(utils.router, prefix='/api/v1/utils', tags=['utils'])

app.include_router(models_runtime.router)
app.include_router(chat_completions.router)
app.include_router(agent_turns.router)
app.include_router(anthropic_messages.router)
app.include_router(app_meta.router)
app.include_router(events_webhooks.router)
app.include_router(oauth_callbacks.router)
app.include_router(static_spa.router)

static_spa.mount_static_and_spa(app)
