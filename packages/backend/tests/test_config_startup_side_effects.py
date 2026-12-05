from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap


def test_config_import_does_not_migrate_or_write_files(tmp_path):
    static = tmp_path / 'static'
    static.mkdir()
    sentinel = static / 'keep.txt'
    sentinel.write_text('preserve until startup', encoding='utf-8')
    script = textwrap.dedent('''
        import json, os, sys
        from pathlib import Path
        import weai.env as settings
        from weai.models.config import Config
        from weai.persistence.v2 import environment
        from weai.persistence.v2.migrations import runner

        settings.ENABLE_DB_MIGRATIONS = True
        settings.DATA_DIR = Path(os.environ['CONFIG_TEST_ROOT']) / 'data'
        calls = []
        runner.run_v2_migrations = lambda: calls.append('migration')
        environment.validate_sync_startup_or_exit = lambda: None
        root = str(Path(os.environ['CONFIG_TEST_ROOT']).resolve()).lower()
        def audit(event, args):
            if event in ('os.mkdir', 'os.remove', 'shutil.copyfile'):
                if any(isinstance(arg, (str, bytes)) and str(arg).lower().startswith(root) for arg in args):
                    calls.append(event)
            elif event == 'open' and args[0] and isinstance(args[0], (str, bytes)):
                mode = args[1] or ''
                if str(args[0]).lower().startswith(root) and any(flag in mode for flag in 'wax+'):
                    calls.append('write')
        sys.addaudithook(audit)
        import weai.config.defaults
        print('CONFIG_AUDIT=' + json.dumps(calls))
    ''')
    env = {
        **os.environ,
        'CONFIG_TEST_ROOT': str(tmp_path),
        'STATIC_DIR': str(static),
        'DATABASE_URL': f'sqlite:///{tmp_path / "config-test.db"}',
        'ENABLE_DB_MIGRATIONS': 'false',
        'AGENT_RUNTIME_SKIP_STARTUP_VALIDATION': 'true',
        'WEAI_SECRET_KEY': 'config-startup-test-secret-32-characters',
        'CUSTOM_NAME': '',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    audit = next(line.removeprefix('CONFIG_AUDIT=') for line in result.stdout.splitlines() if line.startswith('CONFIG_AUDIT='))
    assert json.loads(audit) == []
    assert sentinel.read_text(encoding='utf-8') == 'preserve until startup'


def test_explicit_config_startup_migrates_and_prepares_assets(tmp_path, monkeypatch):
    import weai.config.paths_storage as configuration_paths_storage

    source = tmp_path / 'frontend' / 'static'
    source.mkdir(parents=True)
    (source / 'favicon.png').write_bytes(b'new-favicon')
    target = tmp_path / 'published'
    target.mkdir()
    (target / 'stale.txt').write_text('old asset', encoding='utf-8')
    migrations = []
    monkeypatch.setattr(configuration_paths_storage, 'ENABLE_DB_MIGRATIONS', True)
    monkeypatch.setattr(configuration_paths_storage, 'run_migrations', lambda: migrations.append('migrated'))
    monkeypatch.setattr(configuration_paths_storage, 'CUSTOM_NAME', '')
    monkeypatch.setattr(configuration_paths_storage, 'STATIC_DIR', target)
    monkeypatch.setattr(configuration_paths_storage, 'FRONTEND_BUILD_DIR', source.parent)
    monkeypatch.setattr(configuration_paths_storage, 'UPLOAD_DIR', tmp_path / 'uploads')
    monkeypatch.setattr(configuration_paths_storage, 'CACHE_DIR', tmp_path / 'cache')

    configuration_paths_storage.initialize_config_environment()

    assert migrations == ['migrated']
    assert (target / 'favicon.png').read_bytes() == b'new-favicon'
    assert not (target / 'stale.txt').exists()
    assert (tmp_path / 'uploads').is_dir()
    assert (tmp_path / 'cache').is_dir()
