"""Ensure startup-fetched branding is visible to consumers imported before lifespan."""

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

from weai.bootstrap import lifespan as bootstrap
from weai.config import paths_storage
from weai.utils import webhook


@pytest.fixture
def branding(tmp_path, monkeypatch):
    source = tmp_path / "frontend"
    (source / "static").mkdir(parents=True)
    published = tmp_path / "static"
    monkeypatch.setattr(paths_storage, "ENABLE_DB_MIGRATIONS", False)
    monkeypatch.setattr(paths_storage, "FRONTEND_BUILD_DIR", source)
    monkeypatch.setattr(paths_storage, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(paths_storage, "STATIC_DIR", published)
    monkeypatch.setattr(paths_storage, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(paths_storage, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(paths_storage, "STATIC_SOURCE_DIR", None, raising=False)
    monkeypatch.setattr(paths_storage, "CUSTOM_NAME", "workspace")
    monkeypatch.setattr(paths_storage, "WEAI_NAME", "WeAI")
    monkeypatch.setattr(paths_storage, "WEAI_FAVICON_URL", "/static/favicon.png")
    custom = {"name": "Team Workspace", "logo": "https://assets.example.test/workspace.png"}

    def fetch(url, **kwargs):
        if url == "https://api.openwebui.com/api/v1/custom/workspace":
            return SimpleNamespace(ok=True, json=lambda: custom)
        assert url == custom["logo"]
        return SimpleNamespace(status_code=200, raw=BytesIO(b"custom favicon"))

    monkeypatch.setattr(paths_storage.requests, "get", fetch)
    return custom


@pytest.mark.asyncio
async def test_lifespan_publishes_configured_brand_after_asset_initialization(branding, monkeypatch):
    app = FastAPI()
    app.state.WEAI_NAME = "WeAI"

    class AssetsInitialized(Exception):
        pass

    def stop_before_service_startup():
        raise AssetsInitialized

    monkeypatch.setattr(bootstrap, "THREAD_POOL_SIZE", 0)
    monkeypatch.setattr(bootstrap, "start_logger", stop_before_service_startup)
    with pytest.raises(AssetsInitialized):
        async with bootstrap.lifespan(app):
            pytest.fail("Expected to stop after asset initialization")

    assert (paths_storage.STATIC_DIR / "favicon.png").read_bytes() == b"custom favicon"
    assert app.state.WEAI_NAME == branding["name"]


@pytest.mark.asyncio
async def test_teams_webhook_uses_favicon_loaded_at_startup(branding, monkeypatch):
    paths_storage.initialize_config_environment()
    session = MagicMock()
    response = MagicMock()
    session.post.return_value.__aenter__.return_value = response
    response.headers.getall.return_value = ()
    response.text = AsyncMock(return_value="")
    session.__aenter__.return_value = session
    monkeypatch.setattr(webhook, "validate_url", lambda url: None)
    monkeypatch.setattr(webhook, "get_ssrf_safe_session", lambda: session)

    assert await webhook.post_webhook(branding["name"], "https://webhook.office.com/test", "Saved", {})
    payload = session.post.call_args.kwargs["json"]
    assert payload["sections"][0]["activityImage"] == branding["logo"]


def test_cold_installed_config_import_performs_no_filesystem_writes(tmp_path):
    import os
    import subprocess
    import sys
    import textwrap

    # The installed CLI sets FROM_INIT_PY before its first import of weai.env.
    # Supply distribution metadata as an installed wheel would in this checkout.
    metadata_dir = tmp_path / "weai-0.1.dist-info"
    metadata_dir.mkdir()
    (metadata_dir / "METADATA").write_text("Metadata-Version: 2.1\nName: weai\nVersion: 0.1\n")
    code = textwrap.dedent("""
        import os
        import sys

        writes = []
        def record(event, args):
            if event == 'open':
                if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                    writes.append((event, str(args[0])))
            elif event in {
                'os.mkdir', 'os.rmdir', 'os.remove', 'os.rename', 'os.link',
                'os.symlink', 'os.chmod', 'os.chown', 'os.truncate', 'os.utime',
                'shutil.copyfile', 'shutil.rmtree',
            }:
                writes.append((event, str(args[0])))

        sys.addaudithook(record)
        import weai.config.defaults
        assert not writes, writes
    """)
    env = {
        **os.environ,
        "PYTHONPATH": str(tmp_path),
        "PYTHONDONTWRITEBYTECODE": "1",
        "FROM_INIT_PY": "true",
        "DATA_DIR": str(tmp_path / "data"),
        "STATIC_DIR": str(tmp_path / "static"),
        "DATABASE_URL": f"sqlite:///{tmp_path / 'cold-import.sqlite'}",
        "ENABLE_DB_MIGRATIONS": "false",
        "AGENT_RUNTIME_SKIP_STARTUP_VALIDATION": "true",
        "WEAI_SECRET_KEY": "cold-import-test-secret-32-characters",
        "CUSTOM_NAME": "",
    }
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "data").exists()
