"""Characterization tests for the chats router (listing, search, CRUD, fork/clone, stats export, tags/folders, route precedence)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from weai.internal.db import get_async_session
from weai.models.chat_messages import ChatMessages
from weai.models.chats.repository import Chats
from weai.models.chats.schemas import ChatModel, ChatTitleIdResponse
from weai.models.config import Config
from weai.models.folders import Folders
from weai.models.tags import TagModel, Tags
from weai.models.users import Users
from weai.routers import chats as chats_router
from weai.utils.auth import get_admin_user, get_verified_user


def _make_admin():
    return SimpleNamespace(id='admin-1', role='admin', name='Admin', email='admin@example.com')


def _make_chat(chat_id='chat-1', user_id='admin-1', title='Hello World', folder_id=None, archived=False, pinned=False):
    return ChatModel(
        id=chat_id,
        user_id=user_id,
        title=title,
        chat={
            'title': title,
            'history': {
                'currentId': 'm1',
                'messages': {
                    'm1': {
                        'id': 'm1',
                        'parentId': None,
                        'childrenIds': [],
                        'role': 'user',
                        'content': 'Hello',
                        'timestamp': 1700000000,
                    }
                },
            },
            'messages': [
                {
                    'id': 'm1',
                    'role': 'user',
                    'content': 'Hello',
                    'timestamp': 1700000000,
                }
            ],
        },
        created_at=1700000000,
        updated_at=1700000000,
        archived=archived,
        pinned=pinned,
        meta={},
        folder_id=folder_id,
    )


def _make_title_item(chat_id='chat-1', title='Hello World'):
    return ChatTitleIdResponse(
        id=chat_id,
        title=title,
        updated_at=1700000000,
        created_at=1700000000,
    )


def _build_client(user=None):
    app = FastAPI()
    app.state.redis = None
    app.include_router(chats_router.router, prefix='/api/v1/chats')
    actor = user or _make_admin()

    async def _override_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_verified_user] = lambda: actor
    app.dependency_overrides[get_admin_user] = lambda: actor
    app.dependency_overrides[get_async_session] = _override_db
    return TestClient(app)


def test_chats_static_routes_precede_wildcard_id(monkeypatch):
    """CRITICAL: Static paths (/list, /search, /stats/*, /archived, /pinned, /all*, /tags, /config) must resolve before /{id}."""
    get_by_id_mock = AsyncMock(side_effect=AssertionError('Wildcard /{id} matched a static route!'))
    monkeypatch.setattr(Chats, 'get_chat_by_id_and_user_id', get_by_id_mock)
    monkeypatch.setattr(Chats, 'get_chat_by_id', get_by_id_mock)

    title_item = _make_title_item()
    chat_obj = _make_chat()
    monkeypatch.setattr(Chats, 'get_chat_title_id_list_by_user_id', AsyncMock(return_value=[title_item]))
    monkeypatch.setattr(Chats, 'get_chats_by_user_id_and_search_text', AsyncMock(return_value=[title_item]))
    monkeypatch.setattr(Chats, 'get_archived_chat_list_by_user_id', AsyncMock(return_value=[title_item]))
    monkeypatch.setattr(Chats, 'count_archived_chats_by_user_id', AsyncMock(return_value=1))
    monkeypatch.setattr(Chats, 'get_pinned_chats_by_user_id', AsyncMock(return_value=[title_item]))
    monkeypatch.setattr(Chats, 'get_archived_chats_by_user_id', AsyncMock(return_value=[chat_obj]))
    monkeypatch.setattr(Chats, 'get_chats_by_user_id', AsyncMock(return_value=[chat_obj]))
    monkeypatch.setattr(Chats, 'get_chat_list_by_user_id_and_tag_name', AsyncMock(return_value=[title_item]))
    monkeypatch.setattr(Chats, 'get_chat_list_by_user_id', AsyncMock(return_value=[chat_obj]))
    monkeypatch.setattr(Chats, 'get_chats', AsyncMock(return_value=[chat_obj]))
    monkeypatch.setattr(Users, 'get_users_by_user_ids', AsyncMock(return_value=[_make_admin()]))
    monkeypatch.setattr(Users, 'get_user_by_id', AsyncMock(return_value=_make_admin()))
    monkeypatch.setattr(Tags, 'get_tags_by_user_id', AsyncMock(return_value=[TagModel(id='t1', name='work', user_id='admin-1')]))
    monkeypatch.setattr(ChatMessages, 'get_chat_ids_with_pending_approval', AsyncMock(return_value=set()))
    monkeypatch.setattr(
        Config,
        'get_many',
        AsyncMock(
            return_value={
                'chat.context_compaction.model': '',
                'chat.context_compaction.enable': False,
                'chat.context_compaction.token_threshold': 80000,
                'chat.context_compaction.token_cap': 80000,
                'chat.context_compaction.retention_percentage': 40,
                'chat.context_compaction.prompt_template': 'Summarize',
                'chat.tool_permissions.enable': False,
                'chat.tool_search.enable': True,
                'chat.tool_search.defer_threshold': 0,
                'chat.tool_search.always_loaded': [],
                'chat.tool_search.defer_builtin_tools': True,
            }
        ),
    )

    client = _build_client(_make_admin())

    for path in (
        '/api/v1/chats/list',
        '/api/v1/chats/search?text=hello',
        '/api/v1/chats/archived',
        '/api/v1/chats/archived/count',
        '/api/v1/chats/pinned',
        '/api/v1/chats/all/archived',
        '/api/v1/chats/all/tags',
        '/api/v1/chats/all/db',
        '/api/v1/chats/config',
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f'GET {path} failed with {resp.status_code}: {resp.text}'

    tags_resp = client.post('/api/v1/chats/tags', json={'name': 'work'})
    assert tags_resp.status_code == 200
    assert tags_resp.json()[0]['id'] == 'chat-1'

    assert get_by_id_mock.await_count == 0


def test_chats_crud_fork_clone_and_tags(monkeypatch):
    chat = _make_chat('chat-1')
    cloned = _make_chat('chat-2', title='Clone of Hello World')
    forked = _make_chat('chat-3', title='Fork of Hello World')

    monkeypatch.setattr(Chats, 'insert_new_chat', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'get_chat_by_id_and_user_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'get_accessible_chat_by_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'get_chat_by_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'update_chat_by_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'delete_chat_by_id_and_user_id', AsyncMock(return_value=True))
    monkeypatch.setattr(Chats, 'delete_chat_by_id', AsyncMock(return_value=True))
    monkeypatch.setattr(Chats, 'delete_orphan_tags_for_user', AsyncMock(return_value=None))
    monkeypatch.setattr(Chats, 'get_internal_chat_ids_by_parent_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(Chats, 'get_chat_tags_by_id_and_user_id', AsyncMock(return_value=[TagModel(id='t1', name='work', user_id='admin-1')]))
    monkeypatch.setattr(Tags, 'get_tags_by_ids_and_user_id', AsyncMock(return_value=[TagModel(id='t1', name='work', user_id='admin-1')]))
    monkeypatch.setattr(Chats, 'add_chat_tag_by_id_and_user_id_and_tag_name', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'update_chat_folder_id_by_id_and_user_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Folders, 'get_folders_by_user_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(Chats, 'count_unread_by_folder_ids', AsyncMock(return_value={}))
    monkeypatch.setattr(ChatMessages, 'get_messages_by_chat_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(ChatMessages, 'get_messages_map_by_chat_id', AsyncMock(return_value={}))
    monkeypatch.setattr(Users, 'get_users_by_user_ids', AsyncMock(return_value=[_make_admin()]))
    monkeypatch.setattr(Users, 'get_user_by_id', AsyncMock(return_value=_make_admin()))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value=None))
    monkeypatch.setattr(
        Config,
        'get_many',
        AsyncMock(
            return_value={
                'chat.context_compaction.enable': False,
                'chat.context_compaction.token_threshold': 80000,
                'chat.context_compaction.token_cap': 80000,
                'chat.context_compaction.retention_percentage': 40,
                'chat.context_compaction.prompt_template': '',
            }
        ),
    )

    client = _build_client(_make_admin())

    create_resp = client.post('/api/v1/chats/new', json={'chat': chat.chat})
    assert create_resp.status_code == 200
    assert create_resp.json()['id'] == 'chat-1'

    get_resp = client.get('/api/v1/chats/chat-1')
    assert get_resp.status_code == 200
    assert get_resp.json()['id'] == 'chat-1'

    monkeypatch.setattr(Chats, 'import_chats', AsyncMock(return_value=[cloned]))
    clone_resp = client.post('/api/v1/chats/chat-1/clone', json={'title': 'Clone of Hello World'})
    assert clone_resp.status_code == 200
    assert clone_resp.json()['id'] == 'chat-2'

    monkeypatch.setattr(Chats, 'insert_new_chat', AsyncMock(return_value=forked))
    fork_resp = client.post('/api/v1/chats/chat-1/fork', json={'message_id': 'm1'})
    assert fork_resp.status_code == 200
    assert fork_resp.json()['id'] == 'chat-3'

    tags_resp = client.get('/api/v1/chats/chat-1/tags')
    assert tags_resp.status_code == 200
    assert tags_resp.json()[0]['name'] == 'work'

    del_resp = client.delete('/api/v1/chats/chat-1')
    assert del_resp.status_code == 200
    assert del_resp.json() is True


def test_chats_stats_export(monkeypatch):
    chat = _make_chat('chat-1')
    monkeypatch.setattr(Chats, 'get_chat_by_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'get_chat_by_id_and_user_id', AsyncMock(return_value=chat))
    monkeypatch.setattr(Chats, 'get_chats_by_user_id', AsyncMock(return_value=[chat]))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value=True))

    client = _build_client(_make_admin())

    single_resp = client.get('/api/v1/chats/stats/export/chat-1')
    assert single_resp.status_code == 200
    body = single_resp.json()
    assert body['id'] == 'chat-1'
    assert body['stats']['message_count'] >= 1
