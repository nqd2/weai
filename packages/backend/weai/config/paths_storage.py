"""Paths storage configuration and operations."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
import requests
from weai.env import (
    USE_SLIM,
    BASE_DIR,
    DATA_DIR,
    DATABASE_URL,
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_DB_MIGRATIONS,
    ENV,
    FRONTEND_DIR,
    FRONTEND_BUILD_DIR,
    OFFLINE_MODE,
    WEAI_DIR,
    REDIS_KEY_PREFIX,
    REDIS_SENTINEL_HOSTS,
    REDIS_SENTINEL_PORT,
    REDIS_URL,
    WEAI_AUTH,
    WEAI_FAVICON_URL,
    WEAI_NAME,
    log,
)



def run_migrations():
    log.info('Running migrations')
    from weai.persistence.v2.environment import validate_sync_startup_or_exit
    from weai.persistence.v2.migrations.runner import run_v2_migrations

    validate_sync_startup_or_exit()

    try:
        run_v2_migrations()
    except Exception as e:
        log.exception(f'Error running migrations: {e}')
        raise


STATIC_DIR = Path(os.getenv('STATIC_DIR', WEAI_DIR / 'static')).resolve()


STORAGE_PROVIDER = os.getenv('STORAGE_PROVIDER', 'local')  # defaults to local, s3


STORAGE_LOCAL_CACHE = os.getenv('STORAGE_LOCAL_CACHE', 'true').lower() == 'true'


S3_ACCESS_KEY_ID = os.getenv('S3_ACCESS_KEY_ID', None)


S3_SECRET_ACCESS_KEY = os.getenv('S3_SECRET_ACCESS_KEY', None)


S3_REGION_NAME = os.getenv('S3_REGION_NAME', None)


S3_BUCKET_NAME = os.getenv('S3_BUCKET_NAME', None)


S3_KEY_PREFIX = os.getenv('S3_KEY_PREFIX', None)


S3_ENDPOINT_URL = os.getenv('S3_ENDPOINT_URL', None)


S3_USE_ACCELERATE_ENDPOINT = os.getenv('S3_USE_ACCELERATE_ENDPOINT', 'false').lower() == 'true'


S3_ADDRESSING_STYLE = os.getenv('S3_ADDRESSING_STYLE', None)


S3_ENABLE_TAGGING = os.getenv('S3_ENABLE_TAGGING', 'false').lower() == 'true'


GCS_BUCKET_NAME = os.getenv('GCS_BUCKET_NAME', None)


GOOGLE_APPLICATION_CREDENTIALS_JSON = os.getenv('GOOGLE_APPLICATION_CREDENTIALS_JSON', None)


AZURE_STORAGE_ENDPOINT = os.getenv('AZURE_STORAGE_ENDPOINT', None)


AZURE_STORAGE_CONTAINER_NAME = os.getenv('AZURE_STORAGE_CONTAINER_NAME', None)


AZURE_STORAGE_KEY = os.getenv('AZURE_STORAGE_KEY', None)


UPLOAD_DIR = DATA_DIR / 'uploads'


CACHE_DIR = DATA_DIR / 'cache'


CUSTOM_NAME = os.getenv('CUSTOM_NAME', '')


def initialize_config_environment() -> None:
    """Run migrations and prepare writable assets explicitly during application startup."""
    global STATIC_SOURCE_DIR, WEAI_FAVICON_URL, WEAI_NAME
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if ENABLE_DB_MIGRATIONS:
        run_migrations()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_SOURCE_DIR = FRONTEND_BUILD_DIR / 'static'
    if not STATIC_SOURCE_DIR.is_dir():
        STATIC_SOURCE_DIR = FRONTEND_DIR / 'static'
    if not STATIC_SOURCE_DIR.is_dir():
        STATIC_SOURCE_DIR = BASE_DIR / 'static' / 'static'
    if not STATIC_SOURCE_DIR.is_dir():
        raise RuntimeError(f'Static asset source directory not found: {STATIC_SOURCE_DIR}')

    try:
        if STATIC_DIR.exists():
            for item in STATIC_DIR.iterdir():
                if item.is_file() or item.is_symlink():
                    try:
                        item.unlink()
                    except Exception as e:
                        pass
    except Exception as e:
        pass

    for file_path in STATIC_SOURCE_DIR.glob('**/*'):
        if file_path.is_file():
            target_path = STATIC_DIR / file_path.relative_to(STATIC_SOURCE_DIR)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(file_path, target_path)
            except Exception as e:
                logging.error(f'An error occurred: {e}')

    frontend_favicon = STATIC_SOURCE_DIR / 'favicon.png'

    if frontend_favicon.exists():
        try:
            shutil.copyfile(frontend_favicon, STATIC_DIR / 'favicon.png')
        except Exception as e:
            logging.error(f'An error occurred: {e}')

    frontend_splash = STATIC_SOURCE_DIR / 'splash.png'

    if frontend_splash.exists():
        try:
            shutil.copyfile(frontend_splash, STATIC_DIR / 'splash.png')
        except Exception as e:
            logging.error(f'An error occurred: {e}')

    frontend_loader = STATIC_SOURCE_DIR / 'loader.js'

    if frontend_loader.exists():
        try:
            shutil.copyfile(frontend_loader, STATIC_DIR / 'loader.js')
        except Exception as e:
            logging.error(f'An error occurred: {e}')
    if CUSTOM_NAME:
        try:
            r = requests.get(f'https://api.openwebui.com/api/v1/custom/{CUSTOM_NAME}')
            data = r.json()
            if r.ok:
                if 'logo' in data:
                    WEAI_FAVICON_URL = url = (
                        f'https://api.openwebui.com{data["logo"]}' if data['logo'][0] == '/' else data['logo']
                    )

                    r = requests.get(url, stream=True)
                    if r.status_code == 200:
                        with open(f'{STATIC_DIR}/favicon.png', 'wb') as f:
                            r.raw.decode_content = True
                            shutil.copyfileobj(r.raw, f)

                if 'splash' in data:
                    url = f'https://api.openwebui.com{data["splash"]}' if data['splash'][0] == '/' else data['splash']

                    r = requests.get(url, stream=True)
                    if r.status_code == 200:
                        with open(f'{STATIC_DIR}/splash.png', 'wb') as f:
                            r.raw.decode_content = True
                            shutil.copyfileobj(r.raw, f)

                WEAI_NAME = data['name']
        except Exception as e:
            log.exception(e)
            pass
