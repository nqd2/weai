from __future__ import annotations

import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.constants import ERROR_MESSAGES
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.internal.db import get_async_session
from weai.models.chats.repository import Chats
from weai.models.chats.schemas import ChatForm, ChatImportForm, ChatResponse
from weai.routers.chats.crud import chat_response_for_requester, require_chat_import_permission
from weai.tasks import has_active_tasks
from weai.utils.access_control.folders import has_folder_write_access
from weai.utils.auth import get_verified_user
from weai.utils.chat_fork import build_fork_history

log = logging.getLogger(__name__)

router = APIRouter()


class CloneForm(BaseModel):
    title: str | None = None


class ForkForm(BaseModel):
    message_id: str | None = None


@router.post('/{id}/fork', response_model=ChatResponse | None)
async def fork_chat_by_id(
    request: Request,
    id: str,
    form_data: ForkForm | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)

    chat = await Chats.get_accessible_chat_by_id(id, user, db=db)
    if not chat:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    is_owner = chat.user_id == user.id

    if await has_active_tasks(request.app.state.redis, chat.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Wait for the current response to finish before forking.',
        )

    history = (chat.chat or {}).get('history') or {}
    messages_map = history.get('messages') or {}
    messages_map = await Chats.get_messages_map_by_chat_id(chat.id) or messages_map

    source_message_id = (
        (form_data.message_id if form_data else None) or chat.current_message_id or history.get('currentId')
    )
    if not source_message_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='chat has no messages to fork')

    try:
        fork_history, fork_messages = build_fork_history(messages_map, source_message_id)
    except ValueError as exc:
        detail = str(exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND if detail == 'message not found' else status.HTTP_400_BAD_REQUEST,
            detail=detail,
        ) from exc

    for message in fork_history['messages'].values():
        author = (history.get('messages', {}).get(message['id']) or {}).get('user')
        if isinstance(author, dict) and author.get('id') == message.get('user_id'):
            message['user'] = author
        if message.get('role') != 'assistant' or message.get('done') is not False:
            continue

        # An unfinished message is stale unless it is awaiting tool approval
        output = message.get('output')
        if isinstance(output, list) and any(
            isinstance(item, dict)
            and item.get('type') == 'function_call'
            and item.get('status') in {'pending', 'queued', 'requires_approval'}
            for item in output
        ):
            continue

        message['done'] = True

    updated_chat = {**(chat.chat or {})}
    updated_chat.pop('currentId', None)
    updated_chat.pop('share_mode', None)
    updated_chat.update(
        {
            'originalChatId': chat.id,
            'branchPointMessageId': source_message_id,
            'title': f'{chat.title} (fork)',
            'history': fork_history,
            'messages': fork_messages,
        }
    )
    if not is_owner:
        updated_chat = (await chat_response_for_requester(chat.model_copy(update={'chat': updated_chat}), user, db=db))['chat']
        messages = list((updated_chat.get('history', {}).get('messages') or {}).values())
        messages.extend(updated_chat.get('messages') or [])
        for message in messages:
            if (message.get('user_id') or chat.user_id) == chat.user_id:
                message['user_id'] = user.id
                if message.get('role') == 'user':
                    message['user'] = {'id': user.id, 'name': user.name}
    meta = {
        **((chat.meta or {}) if is_owner else {}),
        'forked_from': chat.id,
        'forked_from_message_id': source_message_id,
    }

    # The source chat's folder may no longer be writable by the caller.
    folder_id = chat.folder_id if is_owner else None
    if folder_id is not None and not await has_folder_write_access(user.id, folder_id, db=db):
        folder_id = None

    fork = await Chats.insert_new_chat(
        str(uuid4()),
        user.id,
        ChatForm(chat=updated_chat, folder_id=folder_id),
        db=db,
        internal_meta=meta,
    )

    if fork and is_owner and chat.variables:
        fork = await Chats.update_chat_variables_by_id(fork.id, chat.variables, db=db, touch=False) or fork

    if not fork:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())

    if is_owner and chat.pinned:
        fork = await Chats.toggle_chat_pinned_by_id(fork.id, db=db) or fork

    await publish_event(
        request,
        EVENTS.CHAT_CLONED,
        actor=user,
        subject_id=fork.id,
        data={'original_chat_id': id, 'forked_from_message_id': source_message_id},
    )
    return ChatResponse.model_validate(fork, from_attributes=True)


@router.post('/{id}/clone', response_model=ChatResponse | None)
async def clone_chat_by_id(
    request: Request,
    form_data: CloneForm,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)

    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if chat:
        updated_chat = {
            **chat.chat,
            'originalChatId': chat.id,
            'branchPointMessageId': chat.chat['history']['currentId'],
            'title': form_data.title if form_data.title else f'Clone of {chat.title}',
        }

        chats = await Chats.import_chats(
            user.id,
            [
                ChatImportForm(
                    **{
                        'chat': updated_chat,
                        'meta': chat.meta,
                        'variables': chat.variables or {},
                        'pinned': chat.pinned,
                        'folder_id': chat.folder_id,
                    }
                )
            ],
            db=db,
        )

        if chats:
            chat = chats[0]
            await publish_event(
                request,
                EVENTS.CHAT_CLONED,
                actor=user,
                subject_id=chat.id,
                data={'original_chat_id': id},
            )
            return ChatResponse.model_validate(chat, from_attributes=True)
        else:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=ERROR_MESSAGES.DEFAULT(),
            )
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())
