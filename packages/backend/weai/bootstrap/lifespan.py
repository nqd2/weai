"""FastAPI application lifespan, runtime config bootstrap, and background recovery loops."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import anyio.to_thread
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, Request
from starlette.datastructures import Headers

from weai.config.webui_chat import THREAD_POOL_SIZE, THREAD_POOL_THREAD_NAME_PREFIX
from weai.config.defaults import async_reset_config, seed_registered_defaults
import weai.config.paths_storage as paths_storage
from weai.env import (
    ENABLE_TOOL_SERVERS,
    INSTANCE_ID,
    REDIS_TASK_TTL,
    RESET_CONFIG_ON_START,
    WEAI_ADMIN_EMAIL,
    WEAI_ADMIN_NAME,
    WEAI_ADMIN_PASSWORD,
    WEBSOCKET_MANAGER,
)
from weai.events.catalog import EVENTS
from weai.events.webhooks import migrate_legacy_webhook_config
from weai.events.bus import publish_event
from weai.models.config import Config
from weai.retrieval.model_factory import get_ef, get_rf
from weai.retrieval.embeddings import get_embedding_function
from weai.retrieval.reranking import get_reranking_function
from weai.socket.sessions import periodic_session_pool_cleanup, periodic_socket_authentication, periodic_usage_pool_cleanup
from weai.socket.emitter import redis_event_listener
import weai.socket.server as _socket_server
from weai.socket import chat_handlers as _socket_chat_handlers, ydoc_handlers as _socket_ydoc_handlers
from weai.tasks import redis_task_command_listener, redis_task_heartbeat
from weai.utils.auth import create_admin_user
from weai.utils.logger import start_logger
from weai.utils.models import get_all_models
from weai.utils.oauth.discovery import (
    OAuthClientInformationFull,
    apply_connection_oauth_options,
    recover_oauth_client_metadata,
    resolve_oauth_client_info,
)
from weai.utils.redis import get_redis_client
from weai.utils.tools.openapi_servers import set_tool_servers

log = logging.getLogger(__name__)


async def agent_runtime_recovery_loop(runtime, *, interval_seconds: int = 15) -> None:
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await runtime.recover_expired_turns()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Agent runtime recovery scan failed')


async def revision_outbox_dispatch_loop(app: FastAPI, *, interval_seconds: int = 3) -> None:
    """Recover revision events committed before a request could publish them."""
    from weai.documents.revision_service import dispatch_pending_outbox
    from weai.internal.db import AsyncSessionLocal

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


async def initialize_runtime_config(app: FastAPI) -> None:
    # Migrate legacy access_control â†’ access_grants on boot.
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    paths_storage.initialize_config_environment()
    app.state.WEAI_NAME = paths_storage.WEAI_NAME
    # Store reference to main event loop for sync->async calls (e.g., embedding generation)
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
        _socket_server.sio.manager_initialized = True
        _socket_server.sio.manager.initialize()

    app.state.periodic_socket_authentication = asyncio.create_task(periodic_socket_authentication())
    app.state.periodic_usage_pool_cleanup = asyncio.create_task(periodic_usage_pool_cleanup())
    app.state.periodic_session_pool_cleanup = asyncio.create_task(periodic_session_pool_cleanup())

    if await Config.get('models.base_models_cache'):
        try:
            await get_all_models(
                Request(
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

    app.state.startup_complete = True
    await publish_event(request, EVENTS.SYSTEM_STARTUP_COMPLETED, source='system')

    yield

    await publish_event(request, EVENTS.SYSTEM_SHUTDOWN_STARTED, source='system')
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
