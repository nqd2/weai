"""Socket.IO connection, usage, chat and direct-stream handlers."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from redis.exceptions import RedisError

from weai.env import WEBSOCKET_MANAGER
from weai.models.chats.repository import Chats
from weai.models.folders import Folders
from weai.models.users import Users
from weai.socket import server
from weai.socket.server import get_room_sid_map
from weai.socket.sessions import (
    get_session_pool_batches,
    get_socket_session_user,
    publish_chat_presence,
    publish_note_presence,
    remove_document_session,
)
from weai.socket.utils import SOCKET_EVENT_LOCKS
from weai.utils.auth import get_verified_user_by_token
from weai.utils.chat_id import is_saved_chat_id
from weai.utils.json_codec import dumps_bytes


@server.sio.on('usage')
async def usage(sid, data):
    if await get_socket_session_user(sid):
        model_id = data['model']
        # Record the timestamp for the last update
        current_time = int(time.time())

        # Store the new usage data and task
        server.USAGE_POOL[model_id] = {
            **(server.USAGE_POOL.get(model_id) or {}),
            sid: {'updated_at': current_time},
        }


@server.sio.event
async def connect(sid, environ, auth):
    user = None
    if auth and 'token' in auth:
        scope = (environ or {}).get('asgi.scope') or {}
        fastapi_app = scope.get('app')
        redis = getattr(getattr(fastapi_app, 'state', None), 'redis', None) or server.REDIS
        user = await get_verified_user_by_token(auth['token'], redis)

        if user:
            socket_user = {
                **user.model_dump(
                    exclude=[
                        'profile_image_url',
                        'profile_banner_image_url',
                        'date_of_birth',
                        'bio',
                        'gender',
                    ]
                ),
                'last_seen_at': int(time.time()),
            }
            server.SESSION_POOL[sid] = socket_user
            await server.sio.save_session(sid, {'user': socket_user, 'token': auth['token']})
            server.LOCAL_AUTHENTICATED_SIDS.add(sid)
            await server.sio.enter_room(sid, f'user:{user.id}')


@server.sio.on('user-join')
async def user_join(sid, data):
    auth = data.get('auth')
    if not auth or 'token' not in auth:
        return

    environ = server.sio.get_environ(sid) or {}
    scope = environ.get('asgi.scope') or {}
    fastapi_app = scope.get('app')
    redis = getattr(getattr(fastapi_app, 'state', None), 'redis', None) or server.REDIS
    user = await get_verified_user_by_token(auth['token'], redis)
    if not user:
        return

    socket_user = {
        **user.model_dump(
            exclude=[
                'profile_image_url',
                'profile_banner_image_url',
                'date_of_birth',
                'bio',
                'gender',
            ]
        ),
        'last_seen_at': int(time.time()),
    }

    server.SESSION_POOL[sid] = {**(server.SESSION_POOL.get(sid) or {}), **socket_user}
    await server.sio.save_session(sid, {'user': socket_user, 'token': auth['token']})
    server.LOCAL_AUTHENTICATED_SIDS.add(sid)
    await server.sio.enter_room(sid, f'user:{user.id}')

    return {'id': user.id, 'name': user.name}


async def refresh_chat_access(chat_id=None):
    # The pool includes sessions on other workers; Socket.IO routes room changes via Redis.
    access = {}
    chat_ids = set()
    for batch in get_session_pool_batches():
        chat_owner_ids: dict[str, str] = {}
        if not chat_id:
            # Owners keep access; role changes and deletion disconnect them separately.
            open_chat_ids: set[str] = set()
            for _, session in batch:
                if not session:
                    continue
                open_chat_ids.update(session.get('chat_ids') or [])
            chat_owner_ids = await Chats.get_owner_ids_by_chat_ids(list(open_chat_ids))
        for sid, session in batch:
            if not session:
                continue
            for cid in session.get('chat_ids') or []:
                if chat_id and cid != chat_id:
                    continue
                if chat_owner_ids.get(cid) == session['id']:
                    continue
                key = (cid, session['id'])
                if key not in access:
                    user = await Users.get_user_by_id(session['id'])
                    access[key] = bool(user and await Chats.get_accessible_chat_by_id(cid, user))
                if not access[key]:
                    await server.sio.leave_room(sid, f'chat:{cid}')
                    chat_ids.add(cid)
                    # Preserve joins/leaves and heartbeats that happened during access checks.
                    current = server.SESSION_POOL.get(sid)
                    if current:
                        server.SESSION_POOL[sid] = {
                            **current,
                            'chat_ids': [id for id in current.get('chat_ids', []) if id != cid],
                        }
                await server.sio.emit(
                    'events', {'chat_id': cid, 'shared': True, 'data': {'type': 'chat:access', 'data': {}}}, to=sid
                )
    for cid in chat_ids:
        await publish_chat_presence(cid)


@server.sio.on('heartbeat')
async def heartbeat(sid, data):
    user = await get_socket_session_user(sid)
    if user:
        server.SESSION_POOL[sid] = {
            **(server.SESSION_POOL.get(sid) or {}),
            **user,
            'last_seen_at': int(time.time()),
        }
        await Users.update_last_active_by_id(user['id'])


async def get_folder_unread_counts(user_id: str) -> dict[str, int]:
    folder_list = await Folders.get_folders_by_user_id(user_id)
    parent_by_id = {folder.id: folder.parent_id for folder in folder_list}
    unread_counts = dict.fromkeys(parent_by_id.keys(), 0)

    direct_unread_counts = await Chats.count_unread_by_folder_ids(user_id, list(parent_by_id.keys()))
    for unread_folder_id, unread_count in direct_unread_counts.items():
        current_id = unread_folder_id
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            if current_id in unread_counts:
                unread_counts[current_id] += unread_count
            current_id = parent_by_id.get(current_id)

    return unread_counts


@server.sio.on('events:chat')
async def chat_events(sid, data):
    user = await get_socket_session_user(sid)
    if not user:
        return

    event_data = data.get('data', {})
    event_type = event_data.get('type')

    if event_type == 'typing':
        chat_id = data.get('chat_id')
        typing_data = event_data.get('data')
        typing = typing_data.get('typing') if isinstance(typing_data, dict) else None
        if not isinstance(chat_id, str) or not is_saved_chat_id(chat_id) or not isinstance(typing, bool):
            return False
        room = f'chat:{chat_id}'
        if sid not in (get_room_sid_map(server.sio.manager, '/', room) or {}):
            return False
        sender = await Users.get_user_by_id(user['id'])
        if not sender or not await Chats.get_accessible_chat_by_id(chat_id, sender, permission='write'):
            return False
        await server.sio.emit(
            'events',
            {
                'chat_id': chat_id,
                'user_id': sender.id,
                'user': {'id': sender.id, 'name': sender.name},
                'shared': True,
                'data': {'type': 'typing', 'data': {'typing': typing}},
            },
            room=room,
            skip_sid=sid,
        )
        return True

    if event_type in {'join', 'leave'}:
        chat_id = data.get('chat_id')
        if not isinstance(chat_id, str) or not is_saved_chat_id(chat_id):
            return False
        async with SOCKET_EVENT_LOCKS.setdefault(('session', sid), asyncio.Lock()):
            if event_type == 'leave':
                await server.sio.leave_room(sid, f'chat:{chat_id}')
            else:
                reader = await Users.get_user_by_id(user['id'])
                if not reader or not await Chats.get_accessible_chat_by_id(chat_id, reader):
                    return False
                await server.sio.enter_room(sid, f'chat:{chat_id}')
            session = server.SESSION_POOL.get(sid)
            if not session:
                await server.sio.leave_room(sid, f'chat:{chat_id}')
                return False
            chat_ids = set(session.get('chat_ids') or [])
            if event_type == 'leave':
                chat_ids.discard(chat_id)
            else:
                chat_ids.add(chat_id)
            server.SESSION_POOL[sid] = {**session, 'chat_ids': list(chat_ids)}
        await publish_chat_presence(chat_id)
        return True

    if event_type == 'last_read_at':
        read_update = await Chats.update_chat_last_read_at_by_id(data['chat_id'], user['id'])
        if not read_update:
            return
        last_read_at, was_unread = read_update
        response_data = {
            'chat_id': data['chat_id'],
            'last_read_at': last_read_at,
        }
        if was_unread:
            response_data['folder_unread_counts'] = await get_folder_unread_counts(user['id'])

        await server.sio.emit(
            'events',
            {
                'chat_id': data['chat_id'],
                'data': {
                    'type': 'chat:list',
                    'data': response_data,
                },
            },
            room=f'user:{user["id"]}',
        )
        try:
            from weai.utils.timers import cancel_timers_for_chat

            await cancel_timers_for_chat(data['chat_id'], 'chat.read', user['id'])
        except Exception:
            server.log.exception('Failed to cancel chat.read timers for chat %s', data.get('chat_id'))


@server.sio.event
async def disconnect(sid, reason=None):
    server.LOCAL_AUTHENTICATED_SIDS.discard(sid)
    if sid in server.SESSION_POOL:
        chat_ids = (server.SESSION_POOL.get(sid) or {}).get('chat_ids', [])
        note_ids = (server.SESSION_POOL.get(sid) or {}).get('note_ids', [])
        del server.SESSION_POOL[sid]
        for note_id in note_ids:
            await server.sio.leave_room(sid, f'note:{note_id}')
            await publish_note_presence(note_id)
        for chat_id in chat_ids:
            await server.sio.leave_room(sid, f'chat:{chat_id}')
            await publish_chat_presence(chat_id)

        # Clean up USAGE_POOL entries for this session
        for model_id, connections in list(server.USAGE_POOL.items()):
            if sid in connections:
                del connections[sid]
                if not connections:
                    del server.USAGE_POOL[model_id]
                else:
                    server.USAGE_POOL[model_id] = connections

    await remove_document_session(sid)


@server.sio.on('*')
async def socket_event_handler(event: Any, sid: str, *args: Any) -> None:
    """Route user-owned stream events to a local queue or another worker."""
    if not isinstance(event, str) or event.count(':') != 2 or not args:
        return

    # The lock keeps arrival order; the sid re-check drops every event after a failed check
    session_check = asyncio.create_task(get_socket_session_user(sid))
    async with SOCKET_EVENT_LOCKS.setdefault(('session', sid), asyncio.Lock()):
        user = await session_check
        if not user or sid not in server.LOCAL_AUTHENTICATED_SIDS or user.get('id') != event.split(':', 1)[0]:
            return

        queue = server.EVENT_QUEUES.get(event)
        if queue is not None:
            await queue.put(args[0])
        elif WEBSOCKET_MANAGER == 'redis':
            try:
                async with server.EVENT_PUBLISH_LOCK:
                    await server.REDIS.publish(server.REDIS_EVENT_CHANNEL, dumps_bytes({'channel': event, 'data': args[0]}))
            except RedisError as e:
                server.log.debug('Failed to relay socket event %s: %s', event, e)
