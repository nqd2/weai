"""Presence, authentication, room membership and session cleanup."""

from __future__ import annotations

import asyncio
import random
import time

from weai.env import REDIS_KEY_PREFIX, WEBSOCKET_MANAGER, WEBSOCKET_REDIS_LOCK_TIMEOUT
from weai.models.config import Config
from weai.models.users import Users
from weai.socket import server
from weai.socket.server import get_room_sid_map
from weai.socket.utils import SOCKET_EVENT_LOCKS
from weai.utils.access_control import has_permission
from weai.utils.auth import get_verified_user_by_token


def get_session_pool_batches():
    """All session pool entries, in bounded batches for the Redis backing."""
    if WEBSOCKET_MANAGER == 'redis':
        return server.SESSION_POOL.scan_batches()
    return [list(server.SESSION_POOL.items())]


async def publish_chat_presence(chat_id: str):
    # Room maps only contain this worker's sockets; the session pool spans workers.
    lock = (
        server.REDIS.lock(
            f'{REDIS_KEY_PREFIX}:chat:{chat_id}:presence:lock',
            timeout=WEBSOCKET_REDIS_LOCK_TIMEOUT,
            blocking_timeout=WEBSOCKET_REDIS_LOCK_TIMEOUT,
        )
        if server.REDIS is not None
        else SOCKET_EVENT_LOCKS.setdefault(('chat', chat_id), asyncio.Lock())
    )
    try:
        async with lock, asyncio.timeout(WEBSOCKET_REDIS_LOCK_TIMEOUT / 2):
            now = time.time()
            people = {}
            for batch in get_session_pool_batches():
                for _, session in batch:
                    if (
                        session
                        and chat_id in (session.get('chat_ids') or [])
                        and now - session.get('last_seen_at', 0) <= server.SESSION_POOL_TIMEOUT
                    ):
                        people[session['id']] = {'id': session['id'], 'name': session.get('name', '')}
            if server.REDIS is not None and not await lock.owned():
                return
            await server.sio.emit(
                'events',
                {
                    'chat_id': chat_id,
                    'shared': True,
                    'data': {
                        'type': 'chat:presence',
                        'data': {'users': sorted(people.values(), key=lambda person: person['id'])},
                    },
                },
                room=f'chat:{chat_id}',
            )
    except Exception:
        server.log.exception('Failed to publish presence for chat %s', chat_id)


async def publish_note_presence(note_id: str):
    lock = (
        server.REDIS.lock(
            f'{REDIS_KEY_PREFIX}:note:{note_id}:presence:lock',
            timeout=WEBSOCKET_REDIS_LOCK_TIMEOUT,
            blocking_timeout=WEBSOCKET_REDIS_LOCK_TIMEOUT,
        )
        if server.REDIS is not None
        else SOCKET_EVENT_LOCKS.setdefault(('note', note_id), asyncio.Lock())
    )
    async with lock, asyncio.timeout(WEBSOCKET_REDIS_LOCK_TIMEOUT / 2):
        now = time.time()
        people = {}
        for batch in get_session_pool_batches():
            for _, session in batch:
                if (
                    not session
                    or note_id not in session.get('note_ids', [])
                    or now - session.get('last_seen_at', 0) > server.SESSION_POOL_TIMEOUT
                ):
                    continue
                location = session.get('note_locations', {}).get(note_id, {})
                previous = people.get(session['id'])
                if previous is None or location.get('updated_at', 0) > previous.get('updated_at', 0):
                    people[session['id']] = {**location, 'id': session['id'], 'name': session.get('name', '')}
        if server.REDIS is not None and not await lock.owned():
            return
        await server.sio.emit(
            'note:presence',
            {'note_id': note_id, 'users': sorted(people.values(), key=lambda person: person['id'])},
            room=f'note:{note_id}',
        )


async def remove_document_session(sid: str):
    for document_id in await server.YDOC_MANAGER.remove_user_from_all_documents(sid):
        async with server.YDOC_MANAGER.lock(document_id):
            await server.sio.leave_room(sid, f'doc_{document_id}')


async def periodic_session_pool_cleanup():
    """Reap orphaned SESSION_POOL entries that missed heartbeats (e.g. crashed instance)."""
    retry_delay = random.uniform(WEBSOCKET_REDIS_LOCK_TIMEOUT / 2, WEBSOCKET_REDIS_LOCK_TIMEOUT)
    renew_interval = max(WEBSOCKET_REDIS_LOCK_TIMEOUT / 2, 0.5)
    while True:
        try:
            if not server.session_aquire_func():
                server.log.debug('Session cleanup lock held by another node. Retrying.')
                await asyncio.sleep(retry_delay)
                continue

            try:
                while True:
                    if not server.session_renew_func():
                        server.log.warning('Unable to renew session cleanup lock. Retrying cleanup ownership.')
                        break

                    now = int(time.time())
                    for batch in get_session_pool_batches():
                        expired = [
                            sid
                            for sid, entry in batch
                            if entry and now - entry.get('last_seen_at', 0) > server.SESSION_POOL_TIMEOUT
                        ]
                        if expired:
                            server.log.warning('Reaping %d orphaned session(s) from the session pool', len(expired))
                            chat_ids = {
                                chat_id
                                for sid, entry in batch
                                if sid in expired
                                for chat_id in entry.get('chat_ids', [])
                            }
                            note_ids = {
                                note_id
                                for sid, entry in batch
                                if sid in expired
                                for note_id in entry.get('note_ids', [])
                            }
                            if WEBSOCKET_MANAGER == 'redis':
                                server.SESSION_POOL.delete_many(*expired)
                            else:
                                for sid in expired:
                                    server.SESSION_POOL.pop(sid, None)
                            for sid, entry in batch:
                                if sid in expired:
                                    for chat_id in entry.get('chat_ids', []):
                                        await server.sio.leave_room(sid, f'chat:{chat_id}')
                                    for note_id in entry.get('note_ids', []):
                                        await server.sio.leave_room(sid, f'note:{note_id}')
                                    await remove_document_session(sid)
                            for chat_id in chat_ids:
                                await publish_chat_presence(chat_id)
                            for note_id in note_ids:
                                await publish_note_presence(note_id)
                        await asyncio.sleep(0)  # don't hold the loop for the whole sweep

                    next_cleanup_at = time.monotonic() + server.SESSION_POOL_TIMEOUT
                    lock_lost = False
                    while True:
                        sleep_for = min(renew_interval, next_cleanup_at - time.monotonic())
                        if sleep_for <= 0:
                            break
                        await asyncio.sleep(sleep_for)
                        if not server.session_renew_func():
                            server.log.warning('Unable to renew session cleanup lock. Retrying cleanup ownership.')
                            lock_lost = True
                            break

                    if lock_lost:
                        break
            finally:
                server.session_release_func()
        except Exception:
            server.log.exception('Session pool cleanup failed. Retrying.')
            await asyncio.sleep(retry_delay)


async def periodic_usage_pool_cleanup():
    retry_delay = random.uniform(WEBSOCKET_REDIS_LOCK_TIMEOUT / 2, WEBSOCKET_REDIS_LOCK_TIMEOUT)
    while True:
        try:
            if not server.aquire_func():
                server.log.debug('Usage cleanup lock held by another node. Retrying.')
                await asyncio.sleep(retry_delay)
                continue

            try:
                while True:
                    if not server.renew_func():
                        server.log.warning('Unable to renew usage cleanup lock. Retrying cleanup ownership.')
                        break

                    now = int(time.time())
                    for model_id, connections in list(server.USAGE_POOL.items()):
                        expired_sids = [
                            sid
                            for sid, details in connections.items()
                            if now - details['updated_at'] > server.TIMEOUT_DURATION
                        ]

                        if connections and not expired_sids:
                            continue

                        for sid in expired_sids:
                            del connections[sid]

                        if not connections:
                            server.log.debug('Cleaning up model %s from usage pool', model_id)
                            try:
                                del server.USAGE_POOL[model_id]
                            except KeyError:
                                pass
                        else:
                            server.USAGE_POOL[model_id] = connections
                    await asyncio.sleep(server.TIMEOUT_DURATION)
            finally:
                server.release_func()
        except Exception:
            server.log.exception('Usage pool cleanup failed. Retrying.')
            await asyncio.sleep(retry_delay)


def get_models_in_use():
    # List models that are currently in use
    models_in_use = list(server.USAGE_POOL.keys())
    return models_in_use


def get_user_id_from_session_pool(sid):
    user = server.SESSION_POOL.get(sid)
    if user:
        return user['id']
    return None


async def periodic_socket_authentication():
    while True:
        await asyncio.sleep(30)
        for sid in tuple(server.LOCAL_AUTHENTICATED_SIDS):
            await get_socket_session_user(sid)


async def get_socket_session_user(sid: str, *, wait_for_disconnect: bool = True) -> dict | None:
    """Session user from this worker's local Socket.IO store; only locally connected sids are ever looked up."""
    try:
        session = await server.sio.get_session(sid)
        if session.get('user') and await get_verified_user_by_token(session.get('token', ''), server.REDIS):
            return session['user']
    except Exception:
        server.log.debug('Socket authentication expired for %s', sid)
    server.LOCAL_AUTHENTICATED_SIDS.discard(sid)
    if wait_for_disconnect:
        await server.sio.disconnect(sid)
    else:
        # Document handlers hold a lock that disconnect cleanup also needs.
        server.sio.start_background_task(server.sio.disconnect, sid)
    return None


def get_session_ids_from_room(room):
    """Get all session IDs from a specific room."""
    members = get_room_sid_map(server.sio.manager, '/', room)
    return list(members) if members else []


def get_session_ids_by_user_ids(user_ids: list[str]) -> list[str]:
    """Get known session IDs for users across the local rooms and shared session pool."""
    if not user_ids:
        return []

    user_ids = set(user_ids)
    session_ids = set()
    for user_id in user_ids:
        session_ids.update(get_session_ids_from_room(f'user:{user_id}'))
    for batch in get_session_pool_batches():
        session_ids.update(sid for sid, user in batch if user and user.get('id') in user_ids)
    return list(session_ids)


async def get_user_ids_from_room(room) -> set[str]:
    users = [await get_socket_session_user(session_id) for session_id in get_session_ids_from_room(room)]
    return {user['id'] for user in users if user}


async def emit_to_users(event: str, data: dict, user_ids: list[str]):
    """
    Send a message to specific users using their user:{id} rooms.

    Args:
        event (str): The event name to emit.
        data (dict): The payload/data to send.
        user_ids (list[str]): The target users' IDs.
    """
    try:
        for user_id in user_ids:
            await server.sio.emit(event, data, room=f'user:{user_id}')
    except Exception as e:
        server.log.debug('Failed to emit event %s to users %s: %s', event, user_ids, e)


async def enter_room_for_users(room: str, user_ids: list[str]):
    """
    Make all sessions of a user join a specific room.
    Args:
        room (str): The room to join.
        user_ids (list[str]): The target user's IDs.
    """
    try:
        default_permissions = await Config.get('user.permissions')
        for user in await Users.get_users_by_user_ids(user_ids):
            if user.role != 'admin' and not await has_permission(user.id, 'features.channels', default_permissions):
                continue

            session_ids = get_session_ids_from_room(f'user:{user.id}')
            for sid in session_ids:
                await server.sio.enter_room(sid, room)
    except Exception as e:
        server.log.debug('Failed to make users %s join room %s: %s', user_ids, room, e)


async def leave_room_for_users(room: str, user_ids: list[str]):
    """Make all sessions of each user leave a room, including sessions on other workers."""
    for sid in get_session_ids_by_user_ids(user_ids):
        try:
            if room.startswith('doc_'):
                document_id = room.removeprefix('doc_')
                async with server.YDOC_MANAGER.lock(document_id):
                    await server.sio.leave_room(sid, room)
                    await server.YDOC_MANAGER.remove_user(document_id, sid)
            elif room.startswith('note:'):
                await leave_note(sid, {'note_id': room.removeprefix('note:')})
            else:
                await server.sio.leave_room(sid, room)
        except Exception as e:
            server.log.debug('Failed to make session %s leave room %s: %s', sid, room, e)


async def disconnect_user_sessions(user_id: str, *, refresh_access: bool = False):
    """Disconnect all Socket.IO sessions belonging to a user.

    Call this when a user's role is changed or the user is deleted so that
    stale role/permission data cached in SESSION_POOL is invalidated.
    The client will automatically reconnect and re-authenticate with
    fresh data from the database.
    """
    session_ids = await disconnect_sessions_for_users([user_id], refresh_access=refresh_access)
    if session_ids:
        server.log.info('Requested disconnect of %s session(s) for user %s', len(session_ids), user_id)


async def disconnect_sessions_for_users(user_ids: list[str], *, refresh_access: bool = False) -> list[str]:
    """Disconnect all Socket.IO sessions belonging to these users and return their session IDs."""
    session_ids = get_session_ids_by_user_ids(user_ids)
    for sid in session_ids:
        if refresh_access:
            try:
                await server.sio.emit('access:updated', {}, to=sid)
            except Exception:
                server.log.exception('Failed to notify session %s about changed access', sid)
        try:
            await server.sio.disconnect(sid)
        except Exception:
            server.log.exception('Failed to disconnect session %s', sid)
    return session_ids
