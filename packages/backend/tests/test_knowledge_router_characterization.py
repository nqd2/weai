"""Characterization tests for the knowledge router (KB CRUD, external connections, upload limits, sync, directories)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from weai.internal.db import get_async_session
from weai.models.access_grants import AccessGrants
from weai.models.config import Config
from weai.models.files import Files
from weai.models.groups import Groups
from weai.models.knowledge import KnowledgeDirectoryModel, KnowledgeModel, KnowledgeResponse, KnowledgeUserResponse, Knowledges
from weai.routers import knowledge as knowledge_router
from weai.utils.auth import get_admin_user, get_verified_user


def _make_admin():
    return SimpleNamespace(id='admin-1', role='admin', name='Admin', email='admin@example.com')


def _make_user():
    return SimpleNamespace(id='user-1', role='user', name='User', email='user@example.com')


def _make_kb(kb_id='kb-1', user_id='admin-1', name='Engineering Docs', description='Specs', meta=None):
    return KnowledgeModel(
        id=kb_id,
        user_id=user_id,
        name=name,
        description=description,
        meta=meta or {},
        created_at=1700000000,
        updated_at=1700000000,
    )


def _make_kb_user_resp(kb_id='kb-1', user_id='admin-1', name='Engineering Docs'):
    return KnowledgeUserResponse(
        id=kb_id,
        user_id=user_id,
        name=name,
        description='Specs',
        meta={},
        created_at=1700000000,
        updated_at=1700000000,
        user=None,
    )


def _build_client(user=None):
    app = FastAPI()
    app.state.EMBEDDING_FUNCTION = AsyncMock(return_value=[0.1, 0.2])
    app.include_router(knowledge_router.router, prefix='/api/v1/knowledge')
    actor = user or _make_admin()

    async def _override_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_verified_user] = lambda: actor
    app.dependency_overrides[get_admin_user] = lambda: actor
    app.dependency_overrides[get_async_session] = _override_db
    return TestClient(app)


def test_knowledge_list_and_create_crud(monkeypatch):
    kb = _make_kb()
    kb_user = _make_kb_user_resp()
    monkeypatch.setattr(Knowledges, 'get_knowledge_bases', AsyncMock(return_value=[kb_user]))
    monkeypatch.setattr(
        Knowledges,
        'search_knowledge_bases',
        AsyncMock(return_value=SimpleNamespace(items=[kb_user], total=1)),
    )
    monkeypatch.setattr(Knowledges, 'insert_new_knowledge', AsyncMock(return_value=kb))
    monkeypatch.setattr(Knowledges, 'get_knowledge_by_id', AsyncMock(return_value=kb))
    monkeypatch.setattr(Knowledges, 'get_all_directories', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_files_by_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_files_with_directory_ids', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_file_count_by_id', AsyncMock(return_value=0))
    monkeypatch.setattr(Knowledges, 'get_file_limits', AsyncMock(return_value={'max_file_count': 10, 'max_file_size': 5}))
    monkeypatch.setattr(Groups, 'get_groups_by_member_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(AccessGrants, 'get_accessible_resource_ids', AsyncMock(return_value={'kb-1'}))
    monkeypatch.setattr(AccessGrants, 'has_access', AsyncMock(return_value=True))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value=None))
    monkeypatch.setattr(
        'weai.retrieval.vector.async_client.ASYNC_VECTOR_DB_CLIENT.upsert',
        AsyncMock(return_value=None),
    )

    client = _build_client(_make_admin())

    resp = client.get('/api/v1/knowledge/')
    assert resp.status_code == 200
    body = resp.json()
    assert body['total'] == 1
    assert body['items'][0]['id'] == 'kb-1'
    assert body['items'][0]['write_access'] is True

    create_resp = client.post(
        '/api/v1/knowledge/create',
        json={'name': 'Engineering Docs', 'description': 'Specs'},
    )
    assert create_resp.status_code == 200
    assert create_resp.json()['id'] == 'kb-1'

    get_resp = client.get('/api/v1/knowledge/kb-1')
    assert get_resp.status_code == 200
    assert get_resp.json()['id'] == 'kb-1'


def test_external_knowledge_connections_crud(monkeypatch):
    store: dict[str, object] = {}

    async def fake_get(key, default=None):
        return store.get(key, default)

    async def fake_upsert(values):
        store.update(values)

    monkeypatch.setattr(Config, 'get', fake_get)
    monkeypatch.setattr(Config, 'upsert', fake_upsert)
    monkeypatch.setattr(Knowledges, 'get_knowledge_bases', AsyncMock(return_value=[]))

    client = _build_client(_make_admin())

    list_resp = client.get('/api/v1/knowledge/external/connections')
    assert list_resp.status_code == 200
    assert list_resp.json() == {'items': [], 'total': 0}

    create_resp = client.post(
        '/api/v1/knowledge/external/connections',
        json={
            'name': 'Internal Qdrant',
            'provider': 'qdrant',
            'endpoint': 'https://qdrant.example.com:6333',
            'auth_config': {'api_key': 'secret-key'},
        },
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created['name'] == 'Internal Qdrant'
    conn_id = created['id']

    get_resp = client.get(f'/api/v1/knowledge/external/connections/{conn_id}')
    assert get_resp.status_code == 200
    assert get_resp.json()['id'] == conn_id

    del_resp = client.delete(f'/api/v1/knowledge/external/connections/{conn_id}')
    assert del_resp.status_code == 200
    assert del_resp.json() is True
    assert client.get('/api/v1/knowledge/external/connections').json() == {'items': [], 'total': 0}


def test_knowledge_upload_limit_validation(monkeypatch):
    kb = _make_kb()
    monkeypatch.setattr(Knowledges, 'get_knowledge_by_id', AsyncMock(return_value=kb))
    monkeypatch.setattr(Knowledges, 'get_file_limits', AsyncMock(return_value={'max_file_count': 2, 'max_file_size': 1}))
    monkeypatch.setattr(Knowledges, 'get_file_count_by_id', AsyncMock(return_value=1))
    monkeypatch.setattr(AccessGrants, 'has_access', AsyncMock(return_value=True))

    async def fake_cfg_get(key, default=None):
        if key == 'knowledge.max_upload_count':
            return 5
        if key == 'rag.file.max_size':
            return 10
        return default

    monkeypatch.setattr(Config, 'get', fake_cfg_get)
    client = _build_client(_make_admin())

    ok = client.post('/api/v1/knowledge/kb-1/files/validate', json={'count': 1, 'file_size': 512})
    assert ok.status_code == 200
    assert ok.json() == {'status': True}

    too_many = client.post('/api/v1/knowledge/kb-1/files/validate', json={'count': 2, 'file_size': 512})
    assert too_many.status_code == 400
    assert 'limit exceeded' in too_many.json()['detail'].lower()

    too_large = client.post('/api/v1/knowledge/kb-1/files/validate', json={'count': 1, 'file_size': 2 * 1024 * 1024})
    assert too_large.status_code == 413


def test_knowledge_sync_diff_and_directories(monkeypatch):
    kb = _make_kb()
    monkeypatch.setattr(Knowledges, 'get_knowledge_by_id', AsyncMock(return_value=kb))
    monkeypatch.setattr(Knowledges, 'get_files_by_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_files_with_directory_ids', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_all_directories', AsyncMock(return_value=[]))
    monkeypatch.setattr(Knowledges, 'get_directory_by_id', AsyncMock(return_value=None))
    monkeypatch.setattr(Knowledges, 'get_file_limits', AsyncMock(return_value={'max_file_count': 10, 'max_file_size': 5}))
    monkeypatch.setattr(Knowledges, 'get_file_count_by_id', AsyncMock(return_value=0))

    created_dir = KnowledgeDirectoryModel(
        id='dir-1',
        knowledge_id='kb-1',
        user_id='admin-1',
        parent_id=None,
        name='Specs',
        created_at=1700000000,
        updated_at=1700000000,
    )
    monkeypatch.setattr(Knowledges, 'create_directory', AsyncMock(return_value=created_dir))
    monkeypatch.setattr(Files, 'get_files_by_ids', AsyncMock(return_value=[]))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value=None))

    client = _build_client(_make_admin())

    sync_resp = client.post(
        '/api/v1/knowledge/kb-1/sync/diff',
        json={
            'manifest': [
                {'filename': 'intro.md', 'path': 'docs', 'checksum': 'abc123', 'size': 42},
            ]
        },
    )
    assert sync_resp.status_code == 200
    sync_body = sync_resp.json()
    assert sync_body['added'] == [{'filename': 'intro.md', 'path': 'docs'}]
    assert sync_body['deleted'] == []
    assert sync_body['unmodified_count'] == 0

    dir_resp = client.post(
        '/api/v1/knowledge/kb-1/dirs/create',
        json={'name': 'Specs', 'parent_id': None},
    )
    assert dir_resp.status_code == 200
    assert dir_resp.json()['id'] == 'dir-1'
    assert dir_resp.json()['name'] == 'Specs'
