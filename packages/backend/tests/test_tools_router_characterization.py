"""Characterization tests for the tools router (CRUD, valves, history, create_new_tools)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from weai.internal.db import get_async_session
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.tool_history import ToolHistories
from weai.models.tools import ToolMeta, ToolModel, Tools, ToolUserModel
from weai.routers import tools as tools_router
from weai.utils.auth import get_admin_user, get_verified_user


def _make_admin():
    return SimpleNamespace(id='admin-1', role='admin', name='Admin', email='admin@example.com')


def _make_tool(tool_id='my_tool', user_id='admin-1', name='My Tool'):
    return ToolModel(
        id=tool_id,
        user_id=user_id,
        name=name,
        content='class Tools:\n    def ping(self) -> str:\n        """Ping."""\n        return "pong"\n',
        specs=[{'name': 'ping', 'description': 'Ping.', 'parameters': {'type': 'object', 'properties': {}}}],
        meta=ToolMeta(description='Test tool'),
        is_active=True,
        created_at=1700000000,
        updated_at=1700000000,
    )


def _make_tool_user(tool_id='my_tool', user_id='admin-1', name='My Tool'):
    return ToolUserModel(
        id=tool_id,
        user_id=user_id,
        name=name,
        content='',
        specs=[{'name': 'ping', 'description': 'Ping.', 'parameters': {'type': 'object', 'properties': {}}}],
        meta=ToolMeta(description='Test tool'),
        is_active=True,
        created_at=1700000000,
        updated_at=1700000000,
        user=None,
    )


def _build_client(user=None):
    app = FastAPI()
    app.state.TOOLS = {}
    app.state.TOOL_CONTENTS = {}
    app.state.TOOL_SERVERS = []
    app.include_router(tools_router.router, prefix='/api/v1/tools')
    actor = user or _make_admin()

    async def _override_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_verified_user] = lambda: actor
    app.dependency_overrides[get_admin_user] = lambda: actor
    app.dependency_overrides[get_async_session] = _override_db
    return TestClient(app)


def test_tools_list_create_get_delete(monkeypatch):
    tool = _make_tool()
    tool_user = _make_tool_user()

    monkeypatch.setattr(Tools, 'get_tools', AsyncMock(return_value=[tool_user]))
    monkeypatch.setattr(Tools, 'get_tool_by_id', AsyncMock(return_value=None))
    monkeypatch.setattr(Tools, 'insert_new_tool', AsyncMock(return_value=tool))
    monkeypatch.setattr(Tools, 'delete_tool_by_id', AsyncMock(return_value=True))
    monkeypatch.setattr(Groups, 'get_groups_by_member_id', AsyncMock(return_value=[]))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value=[]))

    client = _build_client(_make_admin())

    list_resp = client.get('/api/v1/tools/')
    assert list_resp.status_code == 200
    assert list_resp.json()[0]['id'] == 'my_tool'

    # Invalid identifier rejected
    bad_id = client.post(
        '/api/v1/tools/create',
        json={'id': 'not-valid!', 'name': 'Bad', 'content': 'class Tools: pass', 'meta': {}},
    )
    assert bad_id.status_code == 400

    create_resp = client.post(
        '/api/v1/tools/create',
        json={
            'id': 'my_tool',
            'name': 'My Tool',
            'content': 'class Tools:\n    def ping(self) -> str:\n        """Ping."""\n        return "pong"\n',
            'meta': {'description': 'Test tool'},
        },
    )
    assert create_resp.status_code == 200
    assert create_resp.json()['id'] == 'my_tool'

    monkeypatch.setattr(Tools, 'get_tool_by_id', AsyncMock(return_value=tool))
    get_resp = client.get('/api/v1/tools/id/my_tool')
    assert get_resp.status_code == 200
    assert get_resp.json()['id'] == 'my_tool'

    del_resp = client.delete('/api/v1/tools/id/my_tool/delete')
    assert del_resp.status_code == 200
    assert del_resp.json() is True


def test_tools_valves_and_history(monkeypatch):
    tool = _make_tool()
    monkeypatch.setattr(Tools, 'get_tool_by_id', AsyncMock(return_value=tool))
    monkeypatch.setattr(Tools, 'get_tool_valves_by_id', AsyncMock(return_value={'api_key': 'v1'}))
    monkeypatch.setattr(Tools, 'get_user_valves_by_id_and_user_id', AsyncMock(return_value={'mode': 'fast'}))
    monkeypatch.setattr(ToolHistories, 'get_history_by_tool_id', AsyncMock(return_value=[{'id': 'h1', 'version': 1}]))
    monkeypatch.setattr(ToolHistories, 'get_history_by_id', AsyncMock(return_value={'id': 'h1', 'version': 1, 'content': tool.content}))
    monkeypatch.setattr(ToolHistories, 'delete_history_entry', AsyncMock(return_value=True))
    monkeypatch.setattr(Config, 'get', AsyncMock(return_value={}))

    client = _build_client(_make_admin())

    valves_resp = client.get('/api/v1/tools/id/my_tool/valves')
    assert valves_resp.status_code == 200
    assert valves_resp.json() == {'api_key': 'v1'}

    user_valves_resp = client.get('/api/v1/tools/id/my_tool/valves/user')
    assert user_valves_resp.status_code == 200
    assert user_valves_resp.json() == {'mode': 'fast'}

    hist_resp = client.get('/api/v1/tools/id/my_tool/history')
    assert hist_resp.status_code == 200
    assert hist_resp.json() == [{'id': 'h1', 'version': 1}]

    hist_entry_resp = client.get('/api/v1/tools/id/my_tool/history/h1')
    assert hist_entry_resp.status_code == 200
    assert hist_entry_resp.json()['id'] == 'h1'

    hist_del_resp = client.delete('/api/v1/tools/id/my_tool/history/h1')
    assert hist_del_resp.status_code == 200
    assert hist_del_resp.json() is True
