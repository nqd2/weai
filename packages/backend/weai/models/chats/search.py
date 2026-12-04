"""Message search, filters, and snippets for chat lists."""

from __future__ import annotations

import logging
import re

from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import case
from sqlalchemy.sql.expression import bindparam

from weai.internal.db import get_async_db_context
from weai.models.folders import Folders
from weai.utils.text_utils import sanitize_text_for_db

from .schemas import Chat, ChatTitleIdResponse

log = logging.getLogger('weai.models.chats')


CHAT_SEARCH_FILTER_PREFIXES = ('tag:', 'folder:', 'pinned:', 'archived:', 'shared:')


def chat_search_content_query(text: str) -> str:
    words = sanitize_text_for_db(text).lower().strip().split()
    return ' '.join(word for word in words if not word.startswith(CHAT_SEARCH_FILTER_PREFIXES)).strip()


def chat_search_terms(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r'[a-z0-9]+', text.lower())))


def chat_message_list(chat: dict) -> list:
    if not isinstance(chat, dict):
        return []
    history = chat.get('history')
    messages = history.get('messages') if isinstance(history, dict) else None
    if not isinstance(messages, (dict, list)) or not messages:
        messages = chat.get('messages')
    if isinstance(messages, dict):
        return list(messages.values())
    return messages if isinstance(messages, list) else []


def chat_search_snippet(chat: dict, search_text: str, max_length: int = 200) -> str | None:
    search_text = chat_search_content_query(search_text)
    if not search_text:
        return None

    messages = chat_message_list(chat)

    needles = list(dict.fromkeys([search_text, *chat_search_terms(search_text)]))
    for needle in needles:
        for message in messages:
            if not isinstance(message, dict):
                continue

            content = message.get('content')
            if not isinstance(content, str):
                continue

            index = content.lower().find(needle)
            if index == -1:
                continue

            start = max(index - max_length // 2, 0)
            end = min(start + max_length, len(content))
            if index + len(needle) > end:
                end = min(index + len(needle), len(content))
                start = max(end - max_length, 0)

            snippet = ' '.join(content[start:end].split())
            return f'{"..." if start else ""}{snippet}{"..." if end < len(content) else ""}'

    return None


def chat_search_message_content_match_sql(dialect_name: str, key: str) -> str:
    if dialect_name == 'sqlite':
        return f"""
        (
            EXISTS (
                SELECT 1
                FROM json_each(ar_ow_chat.chat, '$.history.messages') AS history_message
                WHERE LOWER(CASE WHEN history_message.type = 'object'
                    THEN history_message.value->>'content' END) LIKE '%' || :{key} || '%'
            )
            OR EXISTS (
                SELECT 1
                FROM json_each(ar_ow_chat.chat, '$.messages') AS legacy_message
                WHERE LOWER(CASE WHEN legacy_message.type = 'object'
                    THEN legacy_message.value->>'content' END) LIKE '%' || :{key} || '%'
            )
        )
        """

    if dialect_name == 'postgresql':
        return f"""
        (
            EXISTS (
                SELECT 1
                FROM ar_ow_chat_message AS message
                WHERE message.chat_id = ar_ow_chat.id
                AND message.user_id = ar_ow_chat.user_id
                AND json_typeof(message.content) = 'string'
                AND LOWER(message.content #>> '{{}}') LIKE '%' || :{key} || '%'
            )
            OR EXISTS (
                SELECT 1
                FROM json_each(CASE WHEN json_typeof(ar_ow_chat.chat#>'{{history,messages}}') = 'object'
                    THEN ar_ow_chat.chat#>'{{history,messages}}' ELSE '{{}}'::json END) AS history_message
                WHERE json_typeof(history_message.value->'content') = 'string'
                AND LOWER(history_message.value->>'content') LIKE '%' || :{key} || '%'
            )
            OR EXISTS (
                SELECT 1
                FROM json_array_elements(CASE WHEN json_typeof(ar_ow_chat.chat->'messages') = 'array'
                    THEN ar_ow_chat.chat->'messages' ELSE '[]'::json END) AS legacy_message
                WHERE json_typeof(legacy_message->'content') = 'string'
                AND LOWER(legacy_message->>'content') LIKE '%' || :{key} || '%'
            )
        )
        """

    raise NotImplementedError(f'Unsupported dialect: {dialect_name}')


class ChatSearchRepository:
    """Message search, filters, and snippets for chat lists."""

    async def get_chats_by_user_id_and_search_text(  # noqa: C901
        self,
        user_id: str,
        search_text: str,
        include_archived: bool = False,
        skip: int = 0,
        limit: int = 60,
        db: AsyncSession | None = None,
    ) -> list[ChatTitleIdResponse]:
        """
        Search chats without loading their bodies, with pagination applied in SQL.
        """
        search_text = sanitize_text_for_db(search_text).lower().strip()

        if not search_text:
            return await self.get_chat_list_by_user_id(
                user_id, include_archived, filter={}, skip=skip, limit=limit, db=db
            )

        search_text_words = search_text.split()

        # search_text might contain 'tag:tag_name' format so we need to extract the tag_name
        tag_ids = [
            word.replace('tag:', '').replace(' ', '_').lower() for word in search_text_words if word.startswith('tag:')
        ]

        # Extract folder names
        folder_names = [word.replace('folder:', '') for word in search_text_words if word.startswith('folder:')]
        folders = await Folders.search_folders_by_names(user_id, folder_names)
        folder_ids = [folder.id for folder in folders]

        is_pinned = None
        if 'pinned:true' in search_text_words:
            is_pinned = True
        elif 'pinned:false' in search_text_words:
            is_pinned = False

        is_archived = None
        if 'archived:true' in search_text_words:
            is_archived = True
        elif 'archived:false' in search_text_words:
            is_archived = False

        is_shared = None
        if 'shared:true' in search_text_words:
            is_shared = True
        elif 'shared:false' in search_text_words:
            is_shared = False

        search_text_words = [word for word in search_text_words if not word.startswith(CHAT_SEARCH_FILTER_PREFIXES)]

        phrase_query = ' '.join(search_text_words).strip()
        # A single-word query is already fully covered by the phrase match
        search_terms = [term for term in chat_search_terms(phrase_query) if term != phrase_query]

        async with get_async_db_context(db) as session:
            stmt = select(
                Chat.id, Chat.title, Chat.updated_at, Chat.created_at, Chat.last_read_at, Chat.archived
            ).filter(Chat.user_id == user_id)
            stmt = stmt.where(Chat.meta['internal'].as_boolean().is_not(True))

            if is_archived is not None:
                stmt = stmt.filter(Chat.archived == is_archived)
            elif not include_archived:
                stmt = stmt.filter(Chat.archived == False)

            if is_pinned is not None:
                stmt = stmt.filter(Chat.pinned == is_pinned)

            if folder_names:
                stmt = stmt.filter(Chat.folder_id.in_(folder_ids))

            # Check if the database dialect is either 'sqlite' or 'postgresql'
            bind = await session.connection()
            dialect_name = bind.dialect.name

            search_params = {}
            exact_match_clause = None
            if phrase_query:
                exact_match_clause = or_(
                    Chat.title.ilike(bindparam('phrase_title_key')),
                    text(chat_search_message_content_match_sql(dialect_name, 'phrase_content_key')),
                )
                search_params.update(
                    {
                        'phrase_title_key': f'%{phrase_query}%',
                        'phrase_content_key': phrase_query,
                    }
                )

                term_clauses = []
                for term_idx, term in enumerate(search_terms):
                    title_key = f'term_title_key_{term_idx}'
                    content_key = f'term_content_key_{term_idx}'
                    term_clauses.append(
                        or_(
                            Chat.title.ilike(bindparam(title_key)),
                            text(chat_search_message_content_match_sql(dialect_name, content_key)),
                        )
                    )
                    search_params[title_key] = f'%{term}%'
                    search_params[content_key] = term

                if term_clauses:
                    stmt = stmt.filter(or_(exact_match_clause, and_(*term_clauses)))
                else:
                    stmt = stmt.filter(exact_match_clause)

            if dialect_name == 'sqlite':
                # Check if there are any tags to filter
                if 'none' in tag_ids:
                    stmt = stmt.filter(
                        text("""
                            NOT EXISTS (
                                SELECT 1
                                FROM json_each(ar_ow_chat.meta, '$.tags') AS tag
                            )
                            """)
                    )
                elif tag_ids:
                    stmt = stmt.filter(
                        and_(
                            *[
                                text(f"""
                                    EXISTS (
                                        SELECT 1
                                        FROM json_each(ar_ow_chat.meta, '$.tags') AS tag
                                        WHERE tag.value = :tag_id_{tag_idx}
                                    )
                                    """).params(**{f'tag_id_{tag_idx}': tag_id})
                                for tag_idx, tag_id in enumerate(tag_ids)
                            ]
                        )
                    )

            elif dialect_name == 'postgresql':
                # Safety filter: JSON field must not contain \u0000
                stmt = stmt.filter(text("ar_ow_chat.chat::text NOT LIKE '%\\\\u0000%'"))

                # Safety filter: title must not contain actual null bytes
                stmt = stmt.filter(text("ar_ow_chat.title::text NOT LIKE '%\\x00%'"))

                if 'none' in tag_ids:
                    stmt = stmt.filter(
                        text("""
                            NOT EXISTS (
                                SELECT 1
                                FROM json_array_elements_text(ar_ow_chat.meta->'tags') AS tag
                            )
                            """)
                    )
                elif tag_ids:
                    stmt = stmt.filter(
                        and_(
                            *[
                                text(f"""
                                    EXISTS (
                                        SELECT 1
                                        FROM json_array_elements_text(ar_ow_chat.meta->'tags') AS tag
                                        WHERE tag = :tag_id_{tag_idx}
                                    )
                                    """).params(**{f'tag_id_{tag_idx}': tag_id})
                                for tag_idx, tag_id in enumerate(tag_ids)
                            ]
                        )
                    )
            else:
                raise NotImplementedError(f'Unsupported dialect: {dialect_name}')

            if exact_match_clause is not None:
                stmt = stmt.order_by(case((exact_match_clause, 0), else_=1), Chat.updated_at.desc(), Chat.id)
            else:
                stmt = stmt.order_by(Chat.updated_at.desc(), Chat.id)

            if search_params:
                stmt = stmt.params(**search_params)

            # Perform pagination at the SQL level
            stmt = stmt.offset(skip).limit(limit)
            result = await session.execute(stmt)
            all_chats = result.mappings().all()

            log.info('The number of chats: %s', len(all_chats))

            # Validate and return chats
            return [ChatTitleIdResponse.model_validate(chat) for chat in all_chats]

    async def get_chat_search_snippets(
        self, ids: list[str], user_id: str, search_text: str, db: AsyncSession | None = None
    ) -> dict[str, str | None]:
        if not ids or not chat_search_content_query(search_text):
            return {}
        async with get_async_db_context(db) as session:
            result = await session.execute(select(Chat.id, Chat.chat).where(Chat.id.in_(ids), Chat.user_id == user_id))
            return {id: chat_search_snippet(body, search_text) for id, body in result.all()}
