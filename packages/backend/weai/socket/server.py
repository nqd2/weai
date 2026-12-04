"""Socket.IO transport configuration, ASGI application and shared process state."""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

import socketio
from socketio.packet import Packet

from weai.config.webui_chat import CORS_ALLOW_ORIGIN
from weai.env import (
    ENABLE_WEBSOCKET_SUPPORT,
    GLOBAL_LOG_LEVEL,
    REDIS_KEY_PREFIX,
    WEBSOCKET_HEARTBEAT_INTERVAL,
    WEBSOCKET_MANAGER,
    WEBSOCKET_REDIS_CLUSTER,
    WEBSOCKET_REDIS_LOCK_TIMEOUT,
    WEBSOCKET_REDIS_OPTIONS,
    WEBSOCKET_REDIS_ROOM_CHANNELS,
    WEBSOCKET_REDIS_URL,
    WEBSOCKET_SENTINEL_HOSTS,
    WEBSOCKET_SENTINEL_PORT,
    WEBSOCKET_SERVER_ENGINEIO_LOGGING,
    WEBSOCKET_SERVER_LOGGING,
    WEBSOCKET_SERVER_PING_INTERVAL,
    WEBSOCKET_SERVER_PING_TIMEOUT,
)
from weai.socket.redis_room_channels import AsyncRedisRoomChannelManager
from weai.socket.utils import CachedRedisDict, RedisDict, RedisLock, YdocManager
from weai.utils.json_codec import SOCKETIO_JSON
from weai.utils.redis import build_sentinel_kwargs, build_sentinel_url, get_redis_connection, get_sentinels_from_env

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)


# Let no connection opened in good faith be dropped without
# cause, and let every message find the room it was meant for.
REDIS = None

def _same_origin_candidates(environ: dict | None) -> set[str]:
    """Derive expected same-origin URLs from the ASGI/WSGI environ (Host and X-Forwarded-*)."""
    if not isinstance(environ, dict):
        return set()
    candidates: set[str] = set()
    host = (environ.get('HTTP_HOST') or '').split(',')[0].strip()
    scheme = (environ.get('wsgi.url_scheme') or 'http').split(',')[0].strip()
    if host:
        candidates.add(f'{scheme}://{host}'.rstrip('/'))
        # Behind TLS-terminating proxies that omit X-Forwarded-Proto, allow matching host on https/http.
        if scheme == 'http':
            candidates.add(f'https://{host}'.rstrip('/'))
    forwarded_host = (environ.get('HTTP_X_FORWARDED_HOST') or '').split(',')[0].strip()
    forwarded_proto = (environ.get('HTTP_X_FORWARDED_PROTO') or '').split(',')[0].strip()
    if forwarded_host or forwarded_proto:
        eff_host = forwarded_host or host
        eff_proto = forwarded_proto or scheme
        if eff_host:
            candidates.add(f'{eff_proto}://{eff_host}'.rstrip('/'))
    return candidates


def is_allowed_socketio_origin(origin: str | None, environ: dict | None = None) -> bool:
    """Allow configured CORS origins as well as same-origin browser WebSocket handshakes."""
    if not origin:
        return True
    normalized = origin.strip().rstrip('/')
    if CORS_ALLOW_ORIGIN == ['*'] or '*' in CORS_ALLOW_ORIGIN:
        return True
    allowed = {item.strip().rstrip('/') for item in CORS_ALLOW_ORIGIN if item and item.strip()}
    if normalized in allowed:
        return True
    return normalized in _same_origin_candidates(environ)


# Socket.IO expects a wildcard string rather than a one-item wildcard list.
SOCKETIO_CORS_ORIGINS = '*' if CORS_ALLOW_ORIGIN == ['*'] else is_allowed_socketio_origin

# Large notes outgrow the 1 MB default; match uvicorn's 16 MiB websocket limit
SOCKETIO_MAX_HTTP_BUFFER_SIZE = 16 * 1024 * 1024


def get_room_sid_map(manager, namespace: str, room: str):
    """Return this process's Socket.IO sid map for a room, without copying it."""
    return manager.rooms.get(namespace, {}).get(room)


class JSONOnlyPacket(Packet):
    """Packet class for JSON-serializable payloads only, skipping python-socketio's per-emit binary scan."""

    uses_binary_events = False

    @classmethod
    def reconstruct_binary(cls, data: Any, attachments: list[bytes]):
        """Normalize client attachments to int lists, the form the Yjs handlers store and apply."""
        return super().reconstruct_binary(data, [list(attachment) for attachment in attachments])


if WEBSOCKET_MANAGER == 'redis':
    sentinel_hosts = WEBSOCKET_SENTINEL_HOSTS or ''
    ws_redis_url = (
        build_sentinel_url(WEBSOCKET_REDIS_URL, sentinel_hosts, WEBSOCKET_SENTINEL_PORT)
        if sentinel_hosts
        else WEBSOCKET_REDIS_URL
    )
    ws_redis_options = (
        {
            'sentinel_kwargs': build_sentinel_kwargs(WEBSOCKET_REDIS_URL, WEBSOCKET_REDIS_OPTIONS),
            **WEBSOCKET_REDIS_OPTIONS,
        }
        if sentinel_hosts
        else WEBSOCKET_REDIS_OPTIONS
    )
    manager_class = AsyncRedisRoomChannelManager if WEBSOCKET_REDIS_ROOM_CHANNELS else socketio.AsyncRedisManager
    redis_manager = manager_class(ws_redis_url, redis_options=ws_redis_options, json=SOCKETIO_JSON)
    sio = socketio.AsyncServer(
        cors_allowed_origins=SOCKETIO_CORS_ORIGINS,
        async_mode='asgi',
        json=SOCKETIO_JSON,
        serializer=JSONOnlyPacket,
        transports=(['websocket'] if ENABLE_WEBSOCKET_SUPPORT else ['polling']),
        allow_upgrades=ENABLE_WEBSOCKET_SUPPORT,
        always_connect=True,
        client_manager=redis_manager,
        logger=WEBSOCKET_SERVER_LOGGING,
        ping_interval=WEBSOCKET_SERVER_PING_INTERVAL,
        ping_timeout=WEBSOCKET_SERVER_PING_TIMEOUT,
        max_http_buffer_size=SOCKETIO_MAX_HTTP_BUFFER_SIZE,
        engineio_logger=WEBSOCKET_SERVER_ENGINEIO_LOGGING,
    )
else:
    sio = socketio.AsyncServer(
        cors_allowed_origins=SOCKETIO_CORS_ORIGINS,
        async_mode='asgi',
        json=SOCKETIO_JSON,
        serializer=JSONOnlyPacket,
        transports=(['websocket'] if ENABLE_WEBSOCKET_SUPPORT else ['polling']),
        allow_upgrades=ENABLE_WEBSOCKET_SUPPORT,
        always_connect=True,
        logger=WEBSOCKET_SERVER_LOGGING,
        ping_interval=WEBSOCKET_SERVER_PING_INTERVAL,
        ping_timeout=WEBSOCKET_SERVER_PING_TIMEOUT,
        max_http_buffer_size=SOCKETIO_MAX_HTTP_BUFFER_SIZE,
        engineio_logger=WEBSOCKET_SERVER_ENGINEIO_LOGGING,
    )


# Timeout duration in seconds
TIMEOUT_DURATION = 3
SESSION_POOL_TIMEOUT = max(WEBSOCKET_HEARTBEAT_INTERVAL * 4, 120) if WEBSOCKET_HEARTBEAT_INTERVAL is not None else 120

# Dictionary to maintain the user pool

if WEBSOCKET_MANAGER == 'redis':
    log.debug('Using Redis to manage websockets.')
    ws_sentinels = get_sentinels_from_env(WEBSOCKET_SENTINEL_HOSTS, WEBSOCKET_SENTINEL_PORT)
    REDIS = get_redis_connection(
        redis_url=WEBSOCKET_REDIS_URL,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
        async_mode=True,
    )

    MODELS = CachedRedisDict(
        f'{REDIS_KEY_PREFIX}:models',
        redis_url=WEBSOCKET_REDIS_URL,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
    )

    SESSION_POOL = RedisDict(
        f'{REDIS_KEY_PREFIX}:session_pool',
        redis_url=WEBSOCKET_REDIS_URL,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
    )
    USAGE_POOL = RedisDict(
        f'{REDIS_KEY_PREFIX}:usage_pool',
        redis_url=WEBSOCKET_REDIS_URL,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
    )

    clean_up_lock = RedisLock(
        redis_url=WEBSOCKET_REDIS_URL,
        lock_name=f'{REDIS_KEY_PREFIX}:usage_cleanup_lock',
        timeout_secs=WEBSOCKET_REDIS_LOCK_TIMEOUT,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
    )
    aquire_func = clean_up_lock.aquire_lock
    renew_func = clean_up_lock.renew_lock
    release_func = clean_up_lock.release_lock

    session_cleanup_lock = RedisLock(
        redis_url=WEBSOCKET_REDIS_URL,
        lock_name=f'{REDIS_KEY_PREFIX}:session_cleanup_lock',
        timeout_secs=WEBSOCKET_REDIS_LOCK_TIMEOUT,
        redis_sentinels=ws_sentinels,
        redis_cluster=WEBSOCKET_REDIS_CLUSTER,
    )
    session_aquire_func = session_cleanup_lock.aquire_lock
    session_renew_func = session_cleanup_lock.renew_lock
    session_release_func = session_cleanup_lock.release_lock
else:
    MODELS = {}

    SESSION_POOL = {}
    USAGE_POOL = {}

    aquire_func = release_func = renew_func = lambda: True
    session_aquire_func = session_release_func = session_renew_func = lambda: True


YDOC_MANAGER = YdocManager(
    redis=REDIS,
    redis_key_prefix=f'{REDIS_KEY_PREFIX}:ydoc:documents',
)

REDIS_EVENT_CHANNEL = f'{REDIS_KEY_PREFIX}:direct_completion'

EVENT_QUEUES: dict[str, asyncio.Queue] = {}
EVENT_PUBLISH_LOCK = asyncio.Lock()


app = socketio.ASGIApp(
    sio,
    socketio_path='/ws/socket.io',
)


LOCAL_AUTHENTICATED_SIDS: set[str] = set()
