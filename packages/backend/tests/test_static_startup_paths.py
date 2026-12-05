from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI


@pytest.mark.asyncio
async def test_static_routes_mount_before_startup_prepares_missing_directory(tmp_path, monkeypatch):
    from weai.bootstrap import static_spa
    from weai.config import paths_storage

    source = tmp_path / 'frontend' / 'static'
    source.mkdir(parents=True)
    (source / 'test.js').write_bytes(b'console.log("ready");')
    published = tmp_path / 'published'
    monkeypatch.setattr(static_spa, 'STATIC_DIR', published)
    monkeypatch.setattr(static_spa, 'FRONTEND_BUILD_DIR', tmp_path / 'no-spa')
    monkeypatch.setattr(static_spa.applications, 'get_swagger_ui_html', static_spa.applications.get_swagger_ui_html)
    monkeypatch.setattr(paths_storage, 'STATIC_DIR', published)
    monkeypatch.setattr(paths_storage, 'FRONTEND_BUILD_DIR', source.parent)
    monkeypatch.setattr(paths_storage, 'ENABLE_DB_MIGRATIONS', False)
    monkeypatch.setattr(paths_storage, 'CUSTOM_NAME', '')
    monkeypatch.setattr(paths_storage, 'UPLOAD_DIR', tmp_path / 'uploads')
    monkeypatch.setattr(paths_storage, 'CACHE_DIR', tmp_path / 'cache')

    app = FastAPI()
    static_spa.mount_static_and_spa(app)
    assert not published.exists()

    paths_storage.initialize_config_environment()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/static/test.js')
    assert response.status_code == 200
    assert response.content == b'console.log("ready");'
