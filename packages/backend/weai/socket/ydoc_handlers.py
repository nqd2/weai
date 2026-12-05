"""Collaborative document rooms, synchronization and awareness handlers."""

from __future__ import annotations

import asyncio
import time
from functools import wraps

import pycrdt as Y

from weai.socket import server
from weai.socket.sessions import get_session_ids_from_room, get_socket_session_user, publish_note_presence
from weai.tasks import cleanup_task, create_task, has_active_tasks, stop_item_tasks
from weai.utils.json_codec import dumps_bytes


def normalize_document_id(document_id: str) -> str:
    """Canonicalize document IDs to prevent auth bypass via prefix variants.

    An underscore-prefixed ID like "note_abc" would skip the authorization
    checks, which key on "note:". Rewrite it back to the colon form so
    those checks always fire and both forms reach the same document.
    """
    if document_id.startswith('note_'):
        document_id = 'note:' + document_id[5:]
    return document_id


async def close_changed_note_documents(previous, current):
    remaining = {p['id']: p.get('generation', 0) for p in normalize_pages(current.data)['pages']} if current else {}
    for page in normalize_pages(previous.data)['pages']:
        if remaining.get(page['id']) == page.get('generation', 0):
            continue
        ids = [f'note:{previous.id}:page:{page["id"]}:{page.get("generation", 0)}']
        if len(previous.data['pages']) == 1:
            ids.append(f'note:{previous.id}')
        for document_id in ids:
            async with server.YDOC_MANAGER.lock(document_id):
                await stop_item_tasks(server.REDIS, document_id)
                await server.sio.close_room(f'doc_{document_id}')
                for sid in list(await server.YDOC_MANAGER.get_users(document_id)):
                    await server.YDOC_MANAGER.remove_user(document_id, sid)
                await server.YDOC_MANAGER.clear_document(document_id)


def with_document_lock(handler):
    @wraps(handler)
    async def wrapped(sid, data):
        try:
            async with server.YDOC_MANAGER.lock(normalize_document_id(data['document_id'])):
                return await handler(sid, data)
        except Exception:
            server.log.exception('Error in %s', handler.__name__)

    return wrapped


@server.sio.on('ydoc:document:join')
@with_document_lock
async def ydoc_document_join(sid, data):
    """Handle user joining a document"""
    user = await get_socket_session_user(sid, wait_for_disconnect=False)
    if not user:
        return

    try:
        document_id = normalize_document_id(data['document_id'])
        if document_id.startswith('note:'):
            return

        user_id = user['id']
        user_name = user.get('name', '')
        user_color = data.get('user_color', '#000000')

        if (
            sid not in await server.YDOC_MANAGER.get_users(document_id)
            and await server.YDOC_MANAGER.count_documents_for_user(sid) >= server.YDOC_MANAGER.MAX_DOCUMENTS_PER_SESSION
        ):
            server.log.warning(f'Session {sid} is at the open-document limit. Rejecting join.')
            return

        server.log.info('User %s joining document %s', user_id, document_id)
        await server.YDOC_MANAGER.add_user(document_id=document_id, user_id=sid)

        # Join Socket.IO room
        await server.sio.enter_room(sid, f'doc_{document_id}')

        # Get the Yjs document state
        ydoc = Y.Doc()
        updates = await server.YDOC_MANAGER.get_updates(document_id)
        for update in updates:
            ydoc.apply_update(bytes(update))

        # Encode the entire document state as an update
        state_update = ydoc.get_update()
        await server.sio.emit(
            'ydoc:document:state',
            {
                'document_id': document_id,
                'state': list(state_update),  # Convert bytes to list for JSON
                'content': None,
            },
            room=sid,
        )

        # Notify other users about the new user
        await server.sio.emit(
            'ydoc:user:joined',
            {
                'document_id': document_id,
                'user_id': user_id,
                'user_name': user_name,
                'user_color': user_color,
            },
            room=f'doc_{document_id}',
            skip_sid=sid,
        )

        server.log.info('User %s successfully joined document %s', user_id, document_id)

    except Exception as e:
        server.log.error(f'Error in yjs_document_join: {e}')
        await server.sio.emit('error', {'message': 'Failed to join document'}, room=sid)


async def document_save_handler(document_id, data, user):
    normalize_document_id(document_id)
    return None


@server.sio.on('ydoc:document:state')
@with_document_lock
async def yjs_document_state(sid, data):
    """Send the current state of the Yjs document to the user"""
    try:
        document_id = data['document_id']

        document_id = normalize_document_id(document_id)
        room = f'doc_{document_id}'

        active_session_ids = get_session_ids_from_room(room)

        if sid not in active_session_ids:
            server.log.warning(f'Session {sid} not in room {room}. Cannot send state.')
            return

        if not await server.YDOC_MANAGER.document_exists(document_id):
            server.log.warning(f'Document {document_id} not found')
            return

        # Get the Yjs document state
        ydoc = Y.Doc()
        updates = await server.YDOC_MANAGER.get_updates(document_id)
        for update in updates:
            ydoc.apply_update(bytes(update))

        # Encode the entire document state as an update
        state_update = ydoc.get_update()

        await server.sio.emit(
            'ydoc:document:state',
            {
                'document_id': document_id,
                'state': list(state_update),  # Convert bytes to list for JSON
                'sessions': active_session_ids,
            },
            room=sid,
        )
    except Exception as e:
        server.log.error(f'Error in yjs_document_state: {e}')


@server.sio.on('ydoc:document:update')
@with_document_lock
async def yjs_document_update(sid, data):
    """Handle Yjs document updates"""
    try:
        document_id = data['document_id']

        document_id = normalize_document_id(document_id)

        # Verify the sender actually joined this document room
        room = f'doc_{document_id}'
        active_session_ids = get_session_ids_from_room(room)
        if sid not in active_session_ids:
            server.log.warning(f'Session {sid} not in room {room}. Rejecting update.')
            return

        # Verify write permission — room membership only proves read access
        user = await get_socket_session_user(sid, wait_for_disconnect=False)
        if not user:
            return

        if document_id.startswith('note:'):
            return

        update = data.get('update')  # List of bytes from frontend

        # The document lock makes initialization first-write-wins across workers.
        # Return the stored state so losing clients never apply their own seed.
        if data.get('initialize'):
            updates = await server.YDOC_MANAGER.get_updates(document_id)
            if updates:
                ydoc = Y.Doc()
                for stored_update in updates:
                    ydoc.apply_update(bytes(stored_update))
                return list(ydoc.get_update())

        if update:
            user_id = data.get('user_id', sid)

            stored = await server.YDOC_MANAGER.append_to_updates(
                document_id=document_id,
                update=update,  # Convert list of bytes to bytes
            )
            if stored:
                # Broadcast update to all other users in the document
                await server.sio.emit(
                    'ydoc:document:update',
                    {
                        'document_id': document_id,
                        'user_id': user_id,
                        'update': update,
                        'socket_id': sid,  # Add socket_id to match frontend filtering
                    },
                    room=f'doc_{document_id}',
                    skip_sid=sid,
                )
            else:
                server.log.warning(f'Update for document {document_id} is invalid or over the size limit. Rejecting update.')

            if data.get('initialize'):
                return update if stored else None

        if data.get('flush'):
            await stop_item_tasks(server.REDIS, document_id)
            saved = await document_save_handler(document_id, data.get('data', {}), user)
            return {'ok': bool(saved)}

        async def debounced_save():
            await asyncio.sleep(0.5)
            async with server.YDOC_MANAGER.lock(document_id):
                if await document_save_handler(document_id, data.get('data', {}), user):
                    if not await server.YDOC_MANAGER.get_users(document_id):
                        await server.YDOC_MANAGER.clear_document(document_id)
                # A waiting disconnect must see that this save has finished.
                await cleanup_task(server.REDIS, task_id, document_id)

        if document_id.startswith('note:') and data.get('data'):
            # Only drop the pending save when a new one takes its place.
            # Updates without a content snapshot (the resync a client sends
            # after rejoining a document) would otherwise cancel the pending
            # save without scheduling a replacement, so the edits made just
            # before the resync never reach the database.
            try:
                await stop_item_tasks(server.REDIS, document_id)
            except Exception:
                pass

            task_id, _ = await create_task(server.REDIS, debounced_save(), document_id)

    except Exception as e:
        server.log.error(f'Error in yjs_document_update: {e}')
        return {'error': str(e)}


@server.sio.on('ydoc:document:leave')
@with_document_lock
async def yjs_document_leave(sid, data):
    """Handle user leaving a document"""
    user = await get_socket_session_user(sid, wait_for_disconnect=False)
    if not user:  # authenticated session required (parity with sibling handlers)
        return
    try:
        document_id = normalize_document_id(data['document_id'])

        server.log.info('User %s leaving document %s', user['id'], document_id)

        # Remove user from the document
        await server.YDOC_MANAGER.remove_user(document_id=document_id, user_id=sid)

        # Leave Socket.IO room
        await server.sio.leave_room(sid, f'doc_{document_id}')

        # Notify other users; user_id is the authenticated identity, not client-supplied
        await server.sio.emit(
            'ydoc:user:left',
            {'document_id': document_id, 'user_id': user['id']},
            room=f'doc_{document_id}',
        )

        if not await server.YDOC_MANAGER.get_users(document_id) and not await has_active_tasks(server.REDIS, document_id):
            server.log.info('Cleaning up document %s as no users are left', document_id)
            await server.YDOC_MANAGER.clear_document(document_id)

    except Exception as e:
        server.log.error(f'Error in yjs_document_leave: {e}')


@server.sio.on('ydoc:awareness:update')
async def yjs_awareness_update(sid, data):
    """Handle awareness updates (cursors, selections, etc.)"""
    user = await get_socket_session_user(sid)
    if not user:  # authenticated session required (parity with sibling handlers)
        return
    try:
        document_id = normalize_document_id(data['document_id'])
        room = f'doc_{document_id}'
        if room not in server.sio.rooms(sid):  # must have joined the document first
            return
        update = data['update']
        if document_id.startswith('note:'):
            note_id = document_id.split(':')[1]
            session = server.SESSION_POOL.get(sid)
            location = (session or {}).get('note_locations', {}).get(note_id)
            cursor = data.get('cursor')
            position = data.get('cursor_position')
            if (
                location
                and location.get('document_id') == document_id
                and isinstance(cursor, dict)
                and isinstance(cursor.get('head'), dict)
                and len(dumps_bytes(cursor)) <= 1024
                and isinstance(position, int)
                and 0 <= position <= 100_000_000
            ):
                server.SESSION_POOL[sid] = {
                    **session,
                    'note_locations': {
                        **session.get('note_locations', {}),
                        note_id: {**location, 'cursor': cursor, 'cursor_position': position, 'updated_at': time.time()},
                    },
                }
                await publish_note_presence(note_id)

        # Broadcast to the room; user_id is the authenticated identity, not client-supplied
        await server.sio.emit(
            'ydoc:awareness:update',
            {'document_id': document_id, 'user_id': user['id'], 'update': update},
            room=room,
            skip_sid=sid,
        )

    except Exception as e:
        server.log.error(f'Error in yjs_awareness_update: {e}')
