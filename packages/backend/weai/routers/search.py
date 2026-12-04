"""Permission-scoped workspace search."""

from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query
from weai.internal.db import get_async_session
from weai.models.access_grants import AccessGrant
from weai.models.chats.schemas import Chat
from weai.models.chats.search import chat_message_list, chat_search_content_query
from weai.models.folders import Folder, Folders
from weai.models.groups import Groups
from weai.utils.auth import get_verified_user
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, literal, or_, select, text, union_all
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()
PAGE_SIZE = 24


class SearchResult(BaseModel):
    id: str
    kind: Literal['chat']
    title: str
    context: str
    snippet: str
    preview: str
    url: str
    updated_at: int
    shared: bool = False
    pinned: bool = False
    rank: int = Field(exclude=True, default=3)


class SearchScope(BaseModel):
    id: str
    name: str
    kind: Literal['folder']


class SearchResponse(BaseModel):
    items: list[SearchResult]
    has_more: bool
    scopes: list[SearchScope]
    kinds: list[str]


def terms_for(query: str) -> list[str]:
    return list(dict.fromkeys(query.lower().split()))[:12]


def pattern(value: str) -> str:
    return '%' + value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def excerpt(content: str, query: str, length: int = 200) -> str:
    content = content or ''
    positions = [content.lower().find(term) for term in terms_for(query)]
    position = min((p for p in positions if p >= 0), default=0)
    start = max(0, position - length // 4)
    return (
        ('…' if start else '')
        + content[start : start + length].strip()
        + ('…' if start + length < len(content) else '')
    )


def chat_passage(data: dict, query: str) -> tuple[str, str | None]:
    messages = [m for m in chat_message_list(data) if isinstance(m, dict) and isinstance(m.get('content'), str)]
    terms = terms_for(query)
    match = next((m for m in messages if terms and all(t in m['content'].lower() for t in terms)), None)
    if match is None:
        match = next((m for m in messages if any(t in m['content'].lower() for t in terms)), None)
    fallback = messages[-1] if messages else {}
    return (match or fallback).get('content', ''), match.get('id') if match else None


def title_rank(title, query: str):
    if not query:
        return literal(3)
    return case((func.lower(title) == query.lower(), 0), (title.ilike(pattern(query), escape='\\'), 1), else_=3)


def message_match_sql(table: str, dialect: str, key: str):
    # Identifiers are internal constants; all user input remains bound parameters.
    if dialect == 'sqlite':
        sources = [f"json_each({table}.chat, '$.history.messages')", f"json_each({table}.chat, '$.messages')"]
        return text(
            '('
            + ' OR '.join(
                f"EXISTS (SELECT 1 FROM {source} AS m WHERE lower(CASE WHEN m.type = 'object' "
                f"AND json_type(m.value, '$.content') = 'text' THEN m.value ->> 'content' END) "
                f"LIKE :{key} ESCAPE '\\')"
                for source in sources
            )
            + ')'
        )
    sources = [
        f"json_each(CASE WHEN json_typeof({table}.chat->'history'->'messages') = 'object' "
        f"THEN {table}.chat->'history'->'messages' ELSE '{{}}'::json END)",
        f"json_array_elements(CASE WHEN json_typeof({table}.chat->'messages') = 'array' "
        f"THEN {table}.chat->'messages' ELSE '[]'::json END)",
    ]
    return text(
        '('
        + ' OR '.join(
            f"EXISTS (SELECT 1 FROM {source} AS m WHERE json_typeof(m.value->'content') = 'string' "
            f"AND lower(m.value->>'content') LIKE :{key} ESCAPE '\\')"
            for source in sources
        )
        + ')'
    )


async def search_workspace(  # noqa: C901 — keep permission scoping and source dispatch together
    db: AsyncSession,
    user,
    query: str = '',
    kind: str = 'all',
    sharing: str = 'all',
    scope: str = '',
    page: int = 1,
    enabled: tuple[str, ...] = ('chat',),
) -> SearchResponse:
    groups = [g.id for g in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)]
    principal = or_(
        and_(AccessGrant.principal_type == 'user', AccessGrant.principal_id == user.id),
        and_(AccessGrant.principal_type == 'group', AccessGrant.principal_id.in_(groups)),
    )

    def granted(resource, resource_id, public=False):
        principals = (
            or_(principal, and_(AccessGrant.principal_type == 'user', AccessGrant.principal_id == '*'))
            if public
            else principal
        )
        return (
            select(AccessGrant.id)
            .where(
                AccessGrant.resource_type == resource,
                AccessGrant.resource_id == resource_id,
                AccessGrant.permission == 'read',
                principals,
            )
            .exists()
        )

    # UNION (not UNION ALL) terminates even if malformed folder data contains a cycle.
    folders = (
        select(Folder.id)
        .where(or_(Folder.user_id == user.id, granted('folder', Folder.id, True)))
        .cte('search_folders', recursive=True)
    )
    folders = folders.union(select(Folder.id).join(folders, Folder.parent_id == folders.c.id))
    folder_rows = (
        await db.execute(
            select(Folder.id, Folder.name, Folder.parent_id, Folder.user_id).where(Folder.id.in_(select(folders.c.id)))
        )
    ).all()
    folder_map = {f.id: f for f in folder_rows}
    scopes = [SearchScope(id='folder:' + f.id, name=f.name, kind='folder') for f in folder_rows]
    scopes.sort(key=lambda s: (s.kind, s.name.lower(), s.id))
    shared_folder_ids = set(
        (
            await db.execute(
                select(Folder.id).where(
                    Folder.id.in_(folder_map),
                    select(AccessGrant.id)
                    .where(
                        AccessGrant.resource_type == 'folder',
                        AccessGrant.resource_id == Folder.id,
                        AccessGrant.permission == 'read',
                    )
                    .exists(),
                )
            )
        ).scalars()
    )
    while True:
        children = {f.id for f in folder_rows if f.parent_id in shared_folder_ids}
        if children.issubset(shared_folder_ids):
            break
        shared_folder_ids |= children
    scoped_folders = set(folder_map)
    if scope.startswith('folder:'):
        root = scope.removeprefix('folder:')
        scoped_folders = {root} if root in folder_map else set()
        while True:
            children = {f.id for f in folder_rows if f.parent_id in scoped_folders}
            if children.issubset(scoped_folders):
                break
            scoped_folders |= children
    if scope and scope not in {s.id for s in scopes}:
        return SearchResponse(items=[], has_more=False, scopes=scopes, kinds=list(enabled))

    words = query.lower().split()
    tag_ids = [word.removeprefix('tag:') for word in words if word.startswith('tag:') and word != 'tag:']
    folder_names = [word.removeprefix('folder:') for word in words if word.startswith('folder:') and word != 'folder:']
    flags = {
        name: value == 'true'
        for name, _, value in (word.partition(':') for word in words)
        if name in ('pinned', 'archived', 'shared') and value in ('true', 'false')
    }
    chat_filtered = bool(tag_ids or folder_names or flags)
    query = chat_search_content_query(query)
    terms = terms_for(query)
    results = []
    dialect = db.bind.dialect.name

    def sharing_filter(owner):
        if sharing == 'mine':
            return owner == user.id
        if sharing == 'shared':
            return owner != user.id
        return True

    def apply_match(stmt, model, body=None):
        params = {}
        for index, term in enumerate(terms):
            key = f'search_{index}'
            params[key] = pattern(term)
            content_match = (
                body.ilike(pattern(term), escape='\\')
                if body is not None
                else message_match_sql(model.__tablename__, dialect, key)
            )
            stmt = stmt.where(or_(model.title.ilike(pattern(term), escape='\\'), content_match))
        return stmt.params(**params)

    def append_result(id, result_kind, title, context, content, url, updated, shared, pinned=False, rank=3):
        results.append(
            SearchResult(
                id=id,
                kind=result_kind,
                title=title or 'Untitled',
                context=context,
                snippet=excerpt(content, query),
                preview=excerpt(content, query, 2400),
                url=url,
                updated_at=updated,
                shared=shared,
                pinned=bool(pinned),
                rank=rank,
            )
        )

    sources = {}
    if 'chat' in enabled and kind in ('all', 'chat') and not scope.startswith('channel:'):
        live_access = or_(Chat.user_id == user.id, Chat.folder_id.in_(select(folders.c.id)))
        rank = (
            title_rank(Chat.title, query)
            if query
            else case((and_(Chat.pinned.is_(True), Chat.user_id == user.id), 0), else_=3)
        )
        stmt = select(Chat).where(
            live_access,
            Chat.archived.is_(flags.get('archived', False)),
            func.coalesce(Chat.meta['internal'].as_boolean(), False).is_(False),
            sharing_filter(Chat.user_id),
        )
        if scope:
            stmt = stmt.where(Chat.folder_id.in_(scoped_folders))
        if chat_filtered:
            stmt = stmt.where(Chat.user_id == user.id)
        if 'pinned' in flags:
            stmt = stmt.where(Chat.pinned.is_(flags['pinned']))
        if 'shared' in flags:
            stmt = stmt.where(Chat.user_id != user.id if flags['shared'] else Chat.user_id == user.id)
        if folder_names:
            matched_folders = await Folders.search_folders_by_names(user.id, folder_names, db=db)
            stmt = stmt.where(Chat.folder_id.in_([folder.id for folder in matched_folders]))
        tags, tag = (
            ("json_each(ar_ow_chat.meta, '$.tags') AS tag", 'tag.value')
            if dialect == 'sqlite'
            else ("json_array_elements_text(ar_ow_chat.meta->'tags') AS tag", 'tag')
        )
        for index, tag_id in enumerate(tag_ids):
            key = f'tag_{index}'
            stmt = stmt.where(
                text(f'NOT EXISTS (SELECT 1 FROM {tags})')
                if tag_id == 'none'
                else text(f'EXISTS (SELECT 1 FROM {tags} WHERE {tag} = :{key})').bindparams(**{key: tag_id})
            )
        sources['chat'] = (Chat, apply_match(stmt, Chat), rank, Chat.updated_at)

    if not sources:
        return SearchResponse(items=[], has_more=False, scopes=scopes, kinds=list(enabled))

    # Page one combined, permission-filtered ID query. Only hydrate the 24 visible
    # results, rather than repeatedly loading full conversation JSON while scrolling.
    candidates = union_all(
        *[
            stmt.with_only_columns(
                literal(source).label('source'),
                model.id.label('id'),
                rank.label('rank'),
                updated.label('updated_at'),
                maintain_column_froms=True,
            )
            for source, (model, stmt, rank, updated) in sources.items()
        ]
    ).subquery()
    matches = (
        await db.execute(
            select(candidates)
            .order_by(candidates.c.rank, candidates.c.updated_at.desc(), candidates.c.source, candidates.c.id)
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    has_more = len(matches) > PAGE_SIZE
    matches = matches[:PAGE_SIZE]
    hydrated = {}
    for source, (model, stmt, _, _) in sources.items():
        ids = [match.id for match in matches if match.source == source]
        if ids:
            hydrated[source] = {row[0].id: row for row in (await db.execute(stmt.where(model.id.in_(ids)))).all()}

    for match in matches:
        row = hydrated.get(match.source, {}).get(match.id)
        if row is None:
            continue  # Access may have been revoked between selecting IDs and hydrating.
        item = row[0]
        if match.source == 'chat':
            content, message_id = chat_passage(item.chat or {}, query)
            folder = folder_map.get(item.folder_id)
            context = folder.name if folder else ('Shared chat' if item.user_id != user.id else 'Personal chat')
            url = '/c/' + item.id
            if message_id:
                url += '?' + urlencode({'message': message_id})
            is_shared = item.user_id != user.id or item.folder_id in shared_folder_ids
            append_result(
                match.source + ':' + item.id,
                'chat',
                item.title,
                context,
                content,
                url,
                match.updated_at,
                is_shared,
                item.pinned and item.user_id == user.id,
                match.rank,
            )

    return SearchResponse(items=results, has_more=has_more, scopes=scopes, kinds=list(enabled))


@router.get('', response_model=SearchResponse)
async def search(
    q: str = Query('', max_length=500),
    kind: Literal['all', 'chat'] = 'all',
    sharing: Literal['all', 'mine', 'shared'] = 'all',
    scope: str = Query('', max_length=200),
    page: int = Query(1, ge=1, le=100_000),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await search_workspace(db, user, q, kind, sharing, scope, page, ('chat',))
