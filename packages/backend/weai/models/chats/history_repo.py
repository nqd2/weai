"""Chat history, message synchronization, and row-locked mutations."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from weai.internal.db import get_async_db, get_async_db_context
from weai.models import chat_history_mutations
from weai.models.chat_messages import ChatMessage, ChatMessages
from weai.utils.dict_utils import sanitize_data_for_db
from weai.utils.message_tree import get_output_text

from .schemas import Chat, ChatModel

log = logging.getLogger('weai.models.chats')


class ChatHistoryRepository:
    """Chat history, message synchronization, and row-locked mutations."""

    @asynccontextmanager
    async def _chat_transaction(self, id: str, db: AsyncSession | None = None):
        # Own the transaction; callers may already have a read session.
        if db is not None:
            yield db, await db.get(Chat, id, with_for_update=True, populate_existing=True)
            return
        async with get_async_db() as session:
            if session.bind.dialect.name == 'sqlite':
                await session.execute(text('BEGIN IMMEDIATE'))
            chat = await session.get(Chat, id, with_for_update=True)
            yield session, chat
            await session.commit()

    @asynccontextmanager
    async def edit_message_output(self, chat_id: str, message_id: str, *, db: AsyncSession | None = None):
        """Read and modify tool state under the same lock, updating both message stores."""
        async with self._chat_transaction(chat_id, db) as (session, chat):
            if chat is None:
                yield None
                return
            history = (chat.chat or {}).get('history') or {}
            message = dict(history.get('messages', {}).get(message_id) or {})
            row = await session.get(ChatMessage, f'{chat_id}-{message_id}')
            if row is not None:
                message.update(
                    {
                        ChatMessages.DB_TO_JSON_KEY_MAP.get(column.key, column.key): getattr(row, column.key)
                        for column in ChatMessage.__table__.columns
                        if column.key not in ChatMessages.EXCLUDED_COLUMNS and getattr(row, column.key) is not None
                    }
                )
                message['id'] = message_id
            if not message:
                yield None
                return
            message = deepcopy(message)
            yield message
            message = self._clean_null_bytes(message)
            history.setdefault('messages', {})[message_id] = message
            chat.chat = {**(chat.chat or {}), 'history': history}
            flag_modified(chat, 'chat')
            await ChatMessages.upsert_message(
                message_id, chat_id, message.get('user_id') or chat.user_id, message, db=session
            )

    def _clean_null_bytes(self, obj):
        """Recursively remove null bytes from strings in dict/list structures."""
        return sanitize_data_for_db(obj)

    def get_current_message_id(self, chat: dict | None) -> str | None:
        chat = chat or {}
        history = chat.get('history') if isinstance(chat.get('history'), dict) else {}
        current_id = history.get('currentId') or chat.get('currentId') or chat.get('branchPointMessageId')
        if current_id:
            return current_id

        messages = chat.get('messages')
        if isinstance(messages, list):
            for message in reversed(messages):
                if isinstance(message, dict) and message.get('id'):
                    return message['id']

        return None

    def _sanitize_chat_row(self, chat_item):
        """
        Clean a Chat SQLAlchemy model's title + chat JSON,
        and return True if anything changed.
        """
        changed = False

        # Clean title
        if chat_item.title:
            cleaned = self._clean_null_bytes(chat_item.title)
            if cleaned != chat_item.title:
                chat_item.title = cleaned
                changed = True

        # Clean JSON
        if chat_item.chat:
            cleaned = self._clean_null_bytes(chat_item.chat)
            if cleaned != chat_item.chat:
                chat_item.chat = cleaned
                changed = True

        return changed

    @staticmethod
    def _last_descendant_id(messages: dict, message_id: str) -> str:
        seen_ids = set()
        while message_id in messages and message_id not in seen_ids:
            seen_ids.add(message_id)
            message = messages[message_id]
            child_ids = message.get('childrenIds') if isinstance(message, dict) else []
            child_ids = child_ids if isinstance(child_ids, list) else []
            # Skip malformed messages and stale links when recovering the branch.
            next_id = next(
                (
                    child_id
                    for child_id in reversed(child_ids)
                    if isinstance(child_id, str)
                    and child_id not in seen_ids
                    and isinstance(child := messages.get(child_id), dict)
                    and child.get('id') == child_id
                    and child.get('role')
                    and child.get('parentId') == message_id
                ),
                None,
            )
            if not next_id:
                break
            message_id = next_id
        return message_id

    @staticmethod
    def _add_child_id_to_parent(messages: dict, parent_id: str | None, child_id: str) -> bool:
        return chat_history_mutations._add_child_id_to_parent(messages, parent_id, child_id)

    def _repair_chat_current_id(self, chat: dict) -> bool:
        history = chat.get('history')
        if not isinstance(history, dict):
            return False

        messages = history.get('messages')
        if not isinstance(messages, dict):
            return False

        changed = False
        for message_id, message in messages.items():
            if not isinstance(message, dict):
                continue
            changed = self._add_child_id_to_parent(messages, message.get('parentId'), message_id) or changed

        current_id = history.get('currentId')
        current_message = messages.get(current_id)
        output = []
        if isinstance(current_message, dict):
            output = current_message.get('output') or []

        output_role = next(
            (item.get('role') for item in output if isinstance(item, dict) and item.get('role')),
            None,
        )
        current_is_bad_leaf = (
            isinstance(current_message, dict)
            and output_role == 'assistant'
            and current_message.get('parentId') is None
            and not current_message.get('timestamp')
            and len(messages) > 1
        )
        if (
            isinstance(current_message, dict)
            and current_message.get('id')
            and current_message.get('role')
            and not current_is_bad_leaf
        ):
            last_descendant_id = self._last_descendant_id(messages, current_id)
            if last_descendant_id != current_id:
                history['currentId'] = last_descendant_id
                return True

            return changed

        latest_leaf_id = None
        latest_timestamp = -1
        for message_id, message in messages.items():
            if not isinstance(message, dict) or not message.get('role'):
                continue

            children_ids = message.get('childrenIds') if isinstance(message.get('childrenIds'), list) else []
            timestamp = message.get('timestamp') or 0
            if len(children_ids) == 0 and timestamp > latest_timestamp:
                latest_leaf_id = message_id
                latest_timestamp = timestamp

        if not latest_leaf_id or latest_leaf_id == current_id:
            return changed

        history['currentId'] = latest_leaf_id
        return True

    async def update_chat_by_id(
        self,
        id: str,
        chat: dict,
        db: AsyncSession | None = None,
        *,
        touch: bool = True,
    ) -> ChatModel | None:
        """Patch top-level chat keys; history is merged so stale writers don't drop messages."""
        try:
            async with self._chat_transaction(id) as (session, chat_item):
                if chat_item is None:
                    return None

                stored = chat_item.chat or {}
                updated = {**stored, **chat}
                if 'history' in chat:
                    # The caller built its history from an earlier read; merge so messages saved since then survive.
                    updated['history'] = self.merge_history(stored.get('history'), chat['history'])
                    for mid, message in (stored.get('history', {}).get('messages') or {}).items():
                        if (message.get('user_id') or chat_item.user_id) != chat_item.user_id or (
                            message.get('role') == 'assistant'
                            and (
                                message.get('done') is False or updated['history']['messages'][mid].get('done') is False
                            )
                        ):
                            updated['history']['messages'][mid] = message
                    updated['history'] = self.merge_history(updated['history'], {})

                updated = self._clean_null_bytes(updated)
                chat_item.chat = updated
                chat_item.title = updated.get('title', 'New Chat')
                if any(key in chat for key in ('history', 'messages', 'currentId', 'branchPointMessageId')):
                    chat_item.current_message_id = self.get_current_message_id(updated)

                if touch:
                    chat_item.updated_at = int(time.time())

                for mid in chat.get('history', {}).get('messages') or {}:
                    message = updated['history']['messages'].get(mid)
                    if (
                        message
                        and message.get('role')
                        and message != (stored.get('history', {}).get('messages') or {}).get(mid)
                    ):
                        await ChatMessages.upsert_message(
                            mid, id, message.get('user_id') or chat_item.user_id, message, db=session
                        )
                return ChatModel.model_validate(chat_item)
        except Exception:
            return

    @staticmethod
    def get_unresolved_parent_ids(messages_map: dict) -> set[str]:
        return chat_history_mutations.get_unresolved_parent_ids(messages_map)

    @staticmethod
    def merge_history(existing_history: dict | None, incoming_history: dict | None) -> dict:
        return chat_history_mutations.merge_history(existing_history, incoming_history)

    @staticmethod
    def delete_message_from_history(history: dict, message_id: str) -> set[str]:
        return chat_history_mutations.delete_message_from_history(history, message_id)

    @staticmethod
    def upsert_message_to_history(history: dict, message_id: str, message: dict) -> dict:
        return chat_history_mutations.upsert_message_to_history(history, message_id, message)

    async def backfill_messages_by_chat_id(self, chat_id: str, user_id: str, messages: dict[str, dict]) -> None:
        """Write messages to the ``chat_message`` table so future lookups
        use the fast path.  Errors are logged but never raised.
        """
        writable = {
            message_id: message
            for message_id, message in messages.items()
            if isinstance(message, dict) and message.get('role')
        }
        try:
            await ChatMessages.upsert_messages(chat_id, user_id, writable)
        except Exception as e:
            log.warning('Backfill failed for chat %s: %s', chat_id, e)

    async def get_messages_map_by_chat_id(self, id: str) -> dict | None:
        """Message map for walking history (see ``get_message_list``).

        Prefer ``chat_message`` rows to avoid loading the large embedded
        history; fall back to the legacy JSON when no rows exist.
        When rows exist but the parent-link graph has gaps (e.g. migration
        failures), missing messages are merged from the legacy history
        and backfilled so future requests self-heal.
        """
        # Fast path: build from normalized chat_message rows.
        messages_map = await ChatMessages.get_messages_map_by_chat_id(id)

        if messages_map is not None:
            unresolved_ids = self.get_unresolved_parent_ids(messages_map)
            if not unresolved_ids:
                return messages_map

            # Graph has gaps — enrich from the legacy embedded history.
            log.info(
                'Chat %s: %d unresolved parent reference(s) in chat_message — enriching from legacy history',
                id,
                len(unresolved_ids),
            )
            chat = await self.get_chat_by_id(id)
            if chat:
                history_messages = chat.chat.get('history', {}).get('messages', {}) or {}
                missing_messages = {
                    message_id: history_messages[message_id]
                    for message_id in unresolved_ids
                    if message_id in history_messages
                }

                if missing_messages:
                    messages_map.update(missing_messages)

                    # Backfill so future requests use the fast path.
                    await self.backfill_messages_by_chat_id(id, chat.user_id, missing_messages)

            return messages_map

        # No rows — fall back to the legacy embedded history.
        chat = await self.get_chat_by_id(id)
        if chat is None:
            return None

        history_messages = chat.chat.get('history', {}).get('messages', {}) or {}

        # Backfill so future requests use the fast path.
        if history_messages:
            await self.backfill_messages_by_chat_id(id, chat.user_id, history_messages)

        return history_messages

    async def get_message_by_id_and_message_id(self, id: str, message_id: str) -> dict | None:
        messages_map = await ChatMessages.get_messages_map_by_chat_id(id)
        if messages_map and message_id in messages_map:
            return messages_map[message_id]

        # Messages the frontend saved straight into the chat blob have no chat_message row yet.
        async with get_async_db_context() as session:
            result = await session.execute(select(Chat.chat[('history', 'messages')]).filter_by(id=id))
            row = result.one_or_none()

        if row is None:
            return None

        messages = row[0] or {}
        return self._clean_null_bytes(messages.get(message_id, {}))

    async def get_message_metadata(
        self,
        chat_id: str,
        message_id: str,
        metadata_key: Literal['files', 'sources', 'embeds'],
    ) -> Any | None:
        """Read one message metadata field without rebuilding the whole history."""
        async with get_async_db_context() as db:
            # Read the column directly; some stored rows cannot be validated as full ChatMessageModel objects.
            result = await db.execute(
                select(getattr(ChatMessage, metadata_key)).where(ChatMessage.id == f'{chat_id}-{message_id}')
            )
            metadata_row = result.first()

        if metadata_row is not None:
            return metadata_row[0]

        chat = await self.get_chat_by_id(chat_id)
        if chat is None:
            return None

        message = chat.chat.get('history', {}).get('messages', {}).get(message_id, {})
        return message.get(metadata_key)

    async def insert_chat_turn(self, chat_id, user, user_message, message_ids):
        from fastapi import HTTPException

        if not await self.get_accessible_chat_by_id(chat_id, user, permission='write'):
            raise HTTPException(403, 'Chat continuation is not allowed.')
        async with self._chat_transaction(chat_id) as (db, chat):
            if not chat:
                raise HTTPException(404, 'Chat not found.')
            history = (chat.chat or {}).get('history') or {'messages': {}, 'currentId': None}
            messages = history.get('messages') or {}
            user_message_id = user_message.get('id')
            assistant_ids = [entry.get('message_id') for entry in message_ids]
            ids = [user_message_id, *assistant_ids] if user_message else assistant_ids
            if not all(isinstance(mid, str) and mid for mid in ids) or len(set(ids)) != len(ids):
                raise HTTPException(409, 'Message already exists or has an invalid ID.')
            # An empty reply may be prepared before the request.
            for mid in assistant_ids:
                existing_reply = messages.get(mid)
                if existing_reply and (
                    existing_reply.get('role') != 'assistant'
                    or existing_reply.get('done')
                    or existing_reply.get('content')
                    or existing_reply.get('output')
                    or (existing_reply.get('user_id') or chat.user_id) != user.id
                    or (user_message and existing_reply.get('parentId') != user_message_id)
                ):
                    raise HTTPException(409, 'Message already exists or has an invalid ID.')
            turn = {}
            parent_id = None
            if user_message:
                existing = messages.get(user_message_id)
                if existing and existing.get('role') != 'user':
                    raise HTTPException(403, 'You can only regenerate replies to user messages.')
                parent_id = existing.get('parentId') if existing else user_message.get('parentId')
                if parent_id is not None and parent_id not in messages:
                    raise HTTPException(409, 'Parent message no longer exists.')
                message = existing or (
                    dict(user_message)
                    if chat.user_id == user.id
                    else {key: user_message[key] for key in ('content', 'files', 'models') if key in user_message}
                )
                if not existing:
                    message.update(
                        id=user_message_id,
                        parentId=parent_id,
                        role='user',
                        childrenIds=[],
                        timestamp=int(time.time()),
                        user_id=user.id,
                        user={'id': user.id, 'name': user.name},
                    )
                elif 'models' in user_message and (existing.get('user_id') or chat.user_id) == user.id:
                    message = {**existing, 'models': user_message['models']}
                turn[user_message_id] = self.upsert_message_to_history(
                    history, user_message_id, self._clean_null_bytes(message)
                )
            for entry in message_ids:
                mid = entry['message_id']
                turn[mid] = self.upsert_message_to_history(
                    history,
                    mid,
                    {
                        'id': mid,
                        'parentId': user_message_id,
                        'childrenIds': [],
                        'role': 'assistant',
                        'content': '',
                        'done': False,
                        'model': entry['model_id'],
                        'modelIdx': entry.get('modelIdx'),
                        'timestamp': int(time.time()),
                        'user_id': user.id,
                    },
                )
            chat.chat = {**(chat.chat or {}), 'history': history}
            flag_modified(chat, 'chat')
            chat.current_message_id = history['currentId']
            chat.updated_at = int(time.time())
            for mid, message in turn.items():
                await ChatMessages.upsert_message(mid, chat_id, message.get('user_id') or chat.user_id, message, db=db)
            if parent_id:
                turn[parent_id] = history['messages'][parent_id]
            return {'messages': turn, 'currentId': history['currentId']}

    async def upsert_message_to_chat_by_id_and_message_id(
        self, id: str, message_id: str, message: dict, *, touch: bool = True
    ) -> ChatModel | None:
        if not message.get('content'):
            output_text = get_output_text(message.get('output'))
            if output_text:
                message['content'] = output_text

        message = self._clean_null_bytes(message)
        message_id = self._clean_null_bytes(message_id)

        try:
            async with self._chat_transaction(id) as (session, chat_item):
                if chat_item is None:
                    return None

                chat = chat_item.chat or {}
                self._repair_chat_current_id(chat)

                history = chat.get('history', {})
                saved_message = self.upsert_message_to_history(history, message_id, message)
                await ChatMessages.upsert_message(
                    message_id, id, saved_message.get('user_id') or chat_item.user_id, saved_message, db=session
                )
                chat['history'] = history
                chat_item.chat = chat  # chat is a fresh dict when the column was empty
                chat_item.title = self._clean_null_bytes(chat.get('title', 'New Chat'))
                chat_item.current_message_id = self.get_current_message_id(chat)
                flag_modified(chat_item, 'chat')

                if touch:
                    chat_item.updated_at = int(time.time())

                updated_chat = ChatModel.model_validate(chat_item)

            return updated_chat
        except Exception:
            return None

    async def delete_message_from_chat_by_id_and_message_id(self, id: str, message_id: str) -> ChatModel | None:
        try:
            async with self._chat_transaction(id) as (session, chat_item):
                if chat_item is None:
                    return None

                chat = chat_item.chat or {}
                self._repair_chat_current_id(chat)

                history = chat.get('history', {})
                parent_id = ((history.get('messages') or {}).get(message_id) or {}).get('parentId')
                deleted_ids = self.delete_message_from_history(history, message_id)
                await ChatMessages.delete_message_ids_by_chat_id(id, deleted_ids, db=session)
                if not deleted_ids:
                    chat_item.chat = chat
                    chat_item.title = self._clean_null_bytes(chat.get('title', 'New Chat'))
                    chat_item.current_message_id = self.get_current_message_id(chat)
                    flag_modified(chat_item, 'chat')

                    return ChatModel.model_validate(chat_item)

                for mid, message in (history.get('messages') or {}).items():
                    if message.get('parentId') == parent_id:
                        await ChatMessages.upsert_message(
                            mid, id, message.get('user_id') or chat_item.user_id, message, db=session
                        )

                chat['history'] = history
                chat_item.chat = chat
                chat_item.title = self._clean_null_bytes(chat.get('title', 'New Chat'))
                chat_item.current_message_id = self.get_current_message_id(chat)
                flag_modified(chat_item, 'chat')
                chat_item.updated_at = int(time.time())

                updated_chat = ChatModel.model_validate(chat_item)

            return updated_chat
        except Exception:
            return None

    async def add_message_status_to_chat_by_id_and_message_id(
        self, id: str, message_id: str, status: dict
    ) -> ChatModel | None:
        try:
            status = self._clean_null_bytes(status)
            async with self._chat_transaction(id) as (session, chat_item):
                if chat_item is None:
                    return None

                chat = chat_item.chat or {}
                self._repair_chat_current_id(chat)
                history = chat.get('history', {})

                if message_id in history.get('messages', {}):
                    status_history = history['messages'][message_id].get('statusHistory', [])
                    status_history.append(status)
                    history['messages'][message_id]['statusHistory'] = status_history
                    message = history['messages'][message_id]
                    await ChatMessages.upsert_message(
                        message_id, id, message.get('user_id') or chat_item.user_id, message, db=session
                    )

                chat['history'] = history
                chat_item.chat = chat
                chat_item.title = self._clean_null_bytes(chat.get('title', 'New Chat'))
                chat_item.current_message_id = self.get_current_message_id(chat)
                flag_modified(chat_item, 'chat')

                return ChatModel.model_validate(chat_item)
        except Exception:
            return None

    async def add_message_files_by_id_and_message_id(
        self, id: str, message_id: str, files: list[dict]
    ) -> list[dict] | None:
        async with self._chat_transaction(id) as (session, chat_item):
            if chat_item is None:
                return None

            chat = chat_item.chat or {}
            history = chat.get('history', {})

            message_files = []

            if message_id in history.get('messages', {}):
                message_files = history['messages'][message_id].get('files', [])
                message_files = message_files + files
                history['messages'][message_id]['files'] = message_files
                message = history['messages'][message_id]
                await ChatMessages.upsert_message(
                    message_id,
                    id,
                    message.get('user_id') or chat_item.user_id,
                    self._clean_null_bytes(message),
                    db=session,
                )

            chat['history'] = history
            chat_item.chat = self._clean_null_bytes(chat)
            # History was mutated in place, so the new blob compares equal to the loaded one.
            flag_modified(chat_item, 'chat')
            chat_item.updated_at = int(time.time())

            return message_files
