"""Providers configuration and operations."""

from __future__ import annotations

import os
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
from weai.utils.json_codec import JSONCodec



ENABLE_DIRECT_CONNECTIONS = os.getenv('ENABLE_DIRECT_CONNECTIONS', 'False').lower() == 'true'


ENABLE_DIRECT_INTEGRATIONS = os.getenv('ENABLE_DIRECT_INTEGRATIONS', 'False').lower() == 'true'


ENABLE_OPENAI_API = os.getenv('ENABLE_OPENAI_API', 'True').lower() == 'true'


OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '')


OPENAI_API_BASE_URL = os.getenv('OPENAI_API_BASE_URL', '')


GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '')


GEMINI_API_BASE_URL = os.getenv('GEMINI_API_BASE_URL', '')


if OPENAI_API_BASE_URL == '':
    OPENAI_API_BASE_URL = 'https://api.openai.com/v1'
else:
    if OPENAI_API_BASE_URL.endswith('/'):
        OPENAI_API_BASE_URL = OPENAI_API_BASE_URL[:-1]


OPENAI_API_KEYS = os.getenv('OPENAI_API_KEYS', '')


OPENAI_API_KEYS = OPENAI_API_KEYS if OPENAI_API_KEYS != '' else OPENAI_API_KEY


OPENAI_API_KEYS = [url.strip() for url in OPENAI_API_KEYS.split(';')]


OPENAI_API_KEYS = OPENAI_API_KEYS


OPENAI_API_BASE_URLS = os.getenv('OPENAI_API_BASE_URLS', '')


OPENAI_API_BASE_URLS = OPENAI_API_BASE_URLS if OPENAI_API_BASE_URLS != '' else OPENAI_API_BASE_URL


OPENAI_API_BASE_URLS = [
    url.strip() if url != '' else 'https://api.openai.com/v1' for url in OPENAI_API_BASE_URLS.split(';')
]


OPENAI_API_BASE_URLS = OPENAI_API_BASE_URLS


OPENAI_API_CONFIGS = {}


_openai_api_configs = os.getenv('OPENAI_API_CONFIGS', '')


if _openai_api_configs:
    try:
        parsed = JSONCodec.loads(_openai_api_configs)
        if isinstance(parsed, dict):
            OPENAI_API_CONFIGS = parsed
        else:
            log.warning('OPENAI_API_CONFIGS must be a JSON object, ignoring')
    except (JSONCodec.JSONDecodeError, TypeError):
        log.warning('OPENAI_API_CONFIGS is not valid JSON, ignoring')


OPENAI_API_KEY = ''


try:
    OPENAI_API_KEY = OPENAI_API_KEYS[OPENAI_API_BASE_URLS.index('https://api.openai.com/v1')]
except Exception:
    pass


OPENAI_API_BASE_URL = 'https://api.openai.com/v1'


ENABLE_BASE_MODELS_CACHE = os.getenv('ENABLE_BASE_MODELS_CACHE', 'False').lower() == 'true'
