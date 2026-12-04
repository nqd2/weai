"""Socket event delivery, completion callbacks and Redis relay."""

from __future__ import annotations

import asyncio
import copy
import time
from contextlib import suppress
from uuid import uuid4

import socketio

from weai.env import WEBSOCKET_EVENT_CALLER_TIMEOUT
from weai.models.chat_messages import ChatMessages
from weai.models.chats.repository import Chats
from weai.socket import server
from weai.socket.sessions import get_session_pool_batches, get_user_id_from_session_pool
from weai.tasks import REDIS_PUBSUB_MAX_RECONNECT_INTERVAL, REDIS_PUBSUB_RECONNECT_INTERVAL
from weai.utils.chat_id import is_saved_chat_id, is_temporary_chat_id
from weai.utils.json_codec import JSONCodec
from weai.utils.redis import get_redis_client


async def redis_event_listener() -> None:
    """Route events received over Redis to their local queues."""
    reconnect_interval = REDIS_PUBSUB_RECONNECT_INTERVAL

    while True:
        pubsub = None
        try:
            # RedisCluster can't route a pubsub subscribe until initialize() fills its slot cache.
            await server.REDIS.initialize()

            pubsub = server.REDIS.pubsub()
            await pubsub.subscribe(server.REDIS_EVENT_CHANNEL)
            reconnect_interval = REDIS_PUBSUB_RECONNECT_INTERVAL

            async for message in pubsub.listen():
                if message['type'] != 'message':
                    continue
                event = JSONCodec.loads(message['data'])
                queue = server.EVENT_QUEUES.get(event['channel'])
                if queue is not None:
                    await queue.put(event['data'])
            server.log.warning('Redis event listener stopped. Retrying.')
        except asyncio.CancelledError:
            raise
        except Exception:
            server.log.exception('Redis event listener failed. Retrying.')
        finally:
            if pubsub:
                with suppress(Exception):
                    await pubsub.aclose()

        await asyncio.sleep(reconnect_interval)
        reconnect_interval = min(reconnect_interval * 2, REDIS_PUBSUB_MAX_RECONNECT_INTERVAL)


async def get_event_emitter(request_info, update_db=True):
    from weai.utils.chat import get_temporary_chat

    redis = get_redis_client(async_mode=True) if is_temporary_chat_id(request_info.get('chat_id')) else None

    last_shared_emit = 0.0
    output = None

    async def __event_emitter__(event_data):
        nonlocal last_shared_emit, output
        user_id = request_info['user_id']
        chat_id = request_info['chat_id']
        message_id = request_info['message_id']
        internal = request_info.get('internal') is True
        save_to_chat = update_db and message_id and is_saved_chat_id(chat_id)

        if internal and event_data.get('type') == 'notification':
            return

        if event_data.get('type') == 'chat:active' and is_saved_chat_id(chat_id):
            pending_approval_ids = await ChatMessages.get_chat_ids_with_pending_approval([chat_id])
            event_data = {
                **event_data,
                'data': {**(event_data.get('data') or {}), 'pending_approval': chat_id in pending_approval_ids},
            }

        room = f'user:{user_id}'
        if is_temporary_chat_id(chat_id):
            owner = await get_temporary_chat(redis, chat_id)
            room = owner['session_id'] if owner and owner['user_id'] == user_id else request_info.get('session_id')
            if not room or get_user_id_from_session_pool(room) != user_id:
                return
        if event_data.get('type') != 'chat:messages':
            await server.sio.emit(
                'events',
                {
                    'chat_id': chat_id,
                    'message_id': message_id,
                    **({'internal': True} if internal else {}),
                    'data': event_data,
                },
                room=room,
            )

        if not internal and is_saved_chat_id(chat_id):
            event_type = event_data.get('type')
            shared_event = None
            if event_type in {
                'chat:messages',
                'chat:active',
                'status',
                'source',
                'citation',
                'files',
                'embeds',
                'chat:message:error',
                'chat:tasks:cancel',
                'chat:message:follow_ups',
            }:
                shared_event = event_data
            elif event_type in {'chat:completion', 'response:completion'}:
                data = event_data.get('data') or {}
                if isinstance(data.get('output'), list):
                    output = copy.deepcopy(data['output'])
                elif event_type == 'response:completion':
                    from weai.utils.response import handle_responses_streaming_event

                    output, _ = handle_responses_streaming_event(data, output or [])
                now = time.monotonic()
                if not (data.get('type') or '').endswith('.delta') or now - last_shared_emit >= 0.15:
                    last_shared_emit = now
                    payload = {
                        key: value
                        for key, value in data.items()
                        if key in {'done', 'error', 'usage', 'finish_reason', 'content', 'selected_model_id', 'sources'}
                    }
                    if output is not None:
                        payload['output'] = output
                    shared_event = {'type': 'chat:completion', 'data': payload}
            if shared_event:
                await server.sio.emit(
                    'events',
                    {
                        'chat_id': chat_id,
                        'message_id': message_id,
                        'user_id': user_id,
                        'shared': True,
                        'data': shared_event,
                    },
                    room=f'chat:{chat_id}',
                    skip_sid=request_info.get('session_id'),
                )

        if save_to_chat:
            event_type = event_data.get('type')

            if event_type == 'status':
                await Chats.add_message_status_to_chat_by_id_and_message_id(
                    request_info['chat_id'],
                    request_info['message_id'],
                    event_data.get('data', {}),
                )

            elif event_type == 'message':
                message = await Chats.get_message_by_id_and_message_id(
                    request_info['chat_id'],
                    request_info['message_id'],
                )

                if message:
                    content = message.get('content', '')
                    content += event_data.get('data', {}).get('content', '')

                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                        request_info['chat_id'],
                        request_info['message_id'],
                        {
                            'content': content,
                        },
                    )

            elif event_type == 'replace':
                content = event_data.get('data', {}).get('content', '')

                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    request_info['chat_id'],
                    request_info['message_id'],
                    {
                        'content': content,
                    },
                )

            elif event_type == 'embeds':
                event_payload = event_data.get('data', {})
                embeds = event_payload.get('embeds', [])

                if not event_payload.get('replace', False):
                    existing_embeds = await Chats.get_message_metadata(chat_id, message_id, 'embeds')
                    if isinstance(existing_embeds, list):
                        embeds.extend(existing_embeds)

                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    chat_id,
                    message_id,
                    {
                        'embeds': embeds,
                    },
                    touch=False,
                )

            elif event_type == 'files':
                files = event_data.get('data', {}).get('files', [])
                existing_files = await Chats.get_message_metadata(chat_id, message_id, 'files')
                if isinstance(existing_files, list):
                    files.extend(existing_files)

                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    chat_id,
                    message_id,
                    {
                        'files': files,
                    },
                    touch=False,
                )

            elif event_type in ('source', 'citation'):
                data = event_data.get('data', {})
                if data.get('type') is None:
                    sources = await Chats.get_message_metadata(chat_id, message_id, 'sources')
                    if not isinstance(sources, list):
                        sources = []
                    sources.append(data)

                    await Chats.upsert_message_to_chat_by_id_and_message_id(
                        chat_id,
                        message_id,
                        {
                            'sources': sources,
                        },
                        touch=False,
                    )

    if 'user_id' in request_info and 'chat_id' in request_info and 'message_id' in request_info:
        return __event_emitter__
    else:
        return None


def get_user_chat_session_id(user_id: str, chat_id: str) -> str | None:
    now = time.time()
    for batch in get_session_pool_batches():
        for session_id, session in batch:
            if (
                session
                and session.get('id') == user_id
                and chat_id in (session.get('chat_ids') or [])
                and now - session.get('last_seen_at', 0) <= server.SESSION_POOL_TIMEOUT
            ):
                return session_id
    return None


async def get_event_call(request_info):
    from weai.utils.chat import get_temporary_chat

    redis = get_redis_client(async_mode=True) if is_temporary_chat_id(request_info.get('chat_id')) else None

    async def __event_caller__(event_data):
        session_id = request_info['session_id']
        if is_temporary_chat_id(request_info['chat_id']):
            owner = await get_temporary_chat(redis, request_info['chat_id'])
            if owner and owner['user_id'] == request_info['user_id']:
                session_id = request_info['session_id'] = owner['session_id']
                if 'session_id' in (event_data.get('data') or {}):
                    event_data = {**event_data, 'data': {**event_data['data'], 'session_id': session_id}}

        # session_id is client-supplied; only the requesting user's own live session may be targeted.
        session = server.SESSION_POOL.get(session_id)
        if session is None or session.get('id') != request_info.get('user_id'):
            server.log.warning(f'Event caller: session {session_id} not owned by requesting user or disconnected')
            return {'error': 'Client session disconnected.'}

        is_input_request = event_data.get('type') in {
            'confirmation',
            'input',
            'request:user_input',
            'request:elicitation',
        }
        interaction_id = str(uuid4()) if is_input_request else None
        timeout = WEBSOCKET_EVENT_CALLER_TIMEOUT
        if event_data.get('type') in ('request:user_input', 'request:elicitation') or (
            event_data.get('type') == 'confirmation' and (event_data.get('data') or {}).get('tool_call')
        ):
            data = dict(event_data.get('data') or {})
            timeout_ms = data.get('timeout_ms', 120_000)
            if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
                timeout_ms = 120_000
            timeout = min(max(timeout_ms / 1000, 60), 240)
            if WEBSOCKET_EVENT_CALLER_TIMEOUT is not None and WEBSOCKET_EVENT_CALLER_TIMEOUT > 0:
                timeout = min(timeout, WEBSOCKET_EVENT_CALLER_TIMEOUT)
        if interaction_id:
            event_data = {**event_data, 'data': {**(event_data.get('data') or {}), 'interaction_id': interaction_id}}

        can_resume = (
            is_input_request
            and 'session_id' not in (event_data.get('data') or {})
            and (is_saved_chat_id(request_info['chat_id']) or is_temporary_chat_id(request_info['chat_id']))
        )
        try:
            async with asyncio.timeout(timeout):
                while True:
                    call_task = asyncio.create_task(
                        server.sio.call(
                            'events',
                            {
                                'chat_id': request_info['chat_id'],
                                'message_id': request_info['message_id'],
                                'data': event_data,
                            },
                            to=session_id,
                            timeout=None,
                        )
                    )
                    try:
                        while (
                            not call_task.done()
                            and get_user_id_from_session_pool(session_id) == request_info['user_id']
                        ):
                            await asyncio.wait({call_task}, timeout=1)
                        if call_task.done():
                            return call_task.result()
                    finally:
                        call_task.cancel()
                        await asyncio.gather(call_task, return_exceptions=True)
                    server.log.warning('Event caller: session %s disconnected before answering', session_id)
                    if not can_resume:
                        return {'error': 'Client session disconnected.'}
                    try:
                        async with asyncio.timeout(60):
                            while True:
                                # Redis session scans are synchronous; keep them off the event loop.
                                if is_temporary_chat_id(request_info['chat_id']):
                                    owner = await get_temporary_chat(redis, request_info['chat_id'])
                                    next_session_id = (
                                        owner['session_id']
                                        if owner and owner['user_id'] == request_info['user_id']
                                        else None
                                    )
                                    if get_user_id_from_session_pool(next_session_id) != request_info['user_id']:
                                        next_session_id = None
                                else:
                                    next_session_id = await asyncio.to_thread(
                                        get_user_chat_session_id, request_info['user_id'], request_info['chat_id']
                                    )
                                if next_session_id is not None:
                                    session_id = request_info['session_id'] = next_session_id
                                    break
                                await asyncio.sleep(1)
                    except TimeoutError:
                        return {'error': 'Client session disconnected.'}
        except (TimeoutError, socketio.exceptions.TimeoutError):
            server.log.warning(f'Event caller timed out for session {session_id}')
            return {'error': 'Event call timed out. The browser tab may be inactive or closed.'}
        finally:
            if interaction_id:
                await server.sio.emit(
                    'events',
                    {
                        'chat_id': request_info.get('chat_id'),
                        'message_id': request_info.get('message_id'),
                        'data': {'type': 'request:interaction:done', 'data': {'interaction_id': interaction_id}},
                    },
                    to=session_id,
                )

    if 'session_id' in request_info and 'chat_id' in request_info and 'message_id' in request_info:
        return __event_caller__
    else:
        return None


get_event_caller = get_event_call
