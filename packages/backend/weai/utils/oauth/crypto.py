from __future__ import annotations

import base64
import hashlib
import logging
import urllib
from datetime import datetime

import aiohttp
from authlib.oauth2.rfc6749.errors import OAuth2Error
from cryptography.fernet import Fernet
from fastapi import HTTPException

from weai.config.webui_chat import CORS_ALLOW_ORIGIN
from weai.env import FRONTEND_BUILD_DIR, OAUTH_CLIENT_INFO_ENCRYPTION_KEY
from weai.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)


DEFAULT_TOKEN_EXPIRY_SECONDS = 3600
NON_EXPIRING_TOKEN_EXPIRES_AT = 253402300799  # 9999-12-31 23:59:59 UTC


def _allowed_frontend_origins() -> list[str]:
    origins: list[str] = []
    for candidate in CORS_ALLOW_ORIGIN or []:
        value = (candidate or '').strip().rstrip('/')
        if not value or value == '*':
            continue
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme in ('http', 'https') and parsed.netloc:
            origin = f'{parsed.scheme}://{parsed.netloc}'
            if origin not in origins:
                origins.append(origin)
    return origins


def _remember_frontend_origin(request) -> None:
    allowed = _allowed_frontend_origins()
    if not allowed:
        return
    headers = getattr(request, 'headers', None) or {}
    session = getattr(request, 'session', None)
    if not isinstance(session, dict):
        return
    for header_name in ('origin', 'referer'):
        raw = (headers.get(header_name) or '').strip()
        if not raw:
            continue
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme in ('http', 'https') and parsed.netloc:
            origin = f'{parsed.scheme}://{parsed.netloc}'
            if origin in allowed:
                session['oauth_frontend_origin'] = origin
                return


def _resolve_frontend_redirect_base(request, weai_url: str | None) -> str:
    fallback = (str(weai_url or getattr(request, 'base_url', ''))).rstrip('/')
    allowed = _allowed_frontend_origins()
    session = getattr(request, 'session', None)
    if allowed and isinstance(session, dict):
        remembered = session.pop('oauth_frontend_origin', None)
        if isinstance(remembered, str) and remembered in allowed:
            return remembered
    if FRONTEND_BUILD_DIR.exists():
        return fallback
    if not allowed:
        return fallback
    base_host = urllib.parse.urlparse(str(getattr(request, 'base_url', '') or '')).hostname
    if base_host:
        for origin in allowed:
            if urllib.parse.urlparse(origin).hostname == base_host:
                return origin
    return allowed[0]


def _normalize_token_expiry(token: dict) -> dict:
    """Ensure a token dict always has a numeric access-token ``expires_at``.

    Resolution order:
    1. If *expires_at* is already present and non-None, trust it.
    2. Else if *expires_in* is present and non-None, compute *expires_at*.
    3. Else if a *refresh_token* is present, fall back to
       ``DEFAULT_TOKEN_EXPIRY_SECONDS`` and log a warning so operators can
       identify providers that omit expiration.
    4. Otherwise treat the token as non-expiring; there is no refresh path to
       recover from a fabricated short expiry.

    Also stamps *issued_at* for auditing.
    """
    token['issued_at'] = datetime.now().timestamp()

    if token.get('expires_at') is not None:
        expires_at = int(token['expires_at'])
    elif token.get('expires_in') is not None:
        expires_at = int(datetime.now().timestamp() + token['expires_in'])
    elif token.get('refresh_token'):
        log.warning(
            "OAuth token response missing both 'expires_in' and 'expires_at'; "
            f'defaulting to {DEFAULT_TOKEN_EXPIRY_SECONDS}s from now'
        )
        expires_at = int(datetime.now().timestamp() + DEFAULT_TOKEN_EXPIRY_SECONDS)
    else:
        log.info(
            "OAuth token response missing 'expires_in', 'expires_at' and 'refresh_token'; treating token as non-expiring"
        )
        expires_at = NON_EXPIRING_TOKEN_EXPIRES_AT

    token['expires_at'] = expires_at
    return token


FERNET = None

if len(OAUTH_CLIENT_INFO_ENCRYPTION_KEY) != 44:
    key_bytes = hashlib.sha256(OAUTH_CLIENT_INFO_ENCRYPTION_KEY.encode()).digest()
    OAUTH_CLIENT_INFO_ENCRYPTION_KEY = base64.urlsafe_b64encode(key_bytes)
else:
    OAUTH_CLIENT_INFO_ENCRYPTION_KEY = OAUTH_CLIENT_INFO_ENCRYPTION_KEY.encode()

try:
    FERNET = Fernet(OAUTH_CLIENT_INFO_ENCRYPTION_KEY)
except Exception as e:
    log.error(f'Error initializing Fernet with provided key: {e}')
    raise


def encrypt_data(data) -> str:
    """Encrypt data for storage"""
    try:
        data_json = JSONCodec.dumps(data)
        encrypted = FERNET.encrypt(data_json.encode()).decode()
        return encrypted
    except Exception as e:
        log.error(f'Error encrypting data: {e}')
        raise


def decrypt_data(data: str):
    """Decrypt data from storage"""
    decrypted = FERNET.decrypt(data.encode()).decode()
    return JSONCodec.loads(decrypted)


def _build_oauth_callback_error_message(e: Exception) -> str:
    """
    Produce a user-facing callback error string with actionable context.
    Keeps the message short and strips newlines for safe redirect usage.
    """
    if isinstance(e, OAuth2Error):
        parts = [p for p in [e.error, e.description] if p]
        detail = ' - '.join(parts)
    elif isinstance(e, HTTPException):
        detail = e.detail if isinstance(e.detail, str) else str(e.detail)
    elif isinstance(e, aiohttp.ClientResponseError):
        detail = f'Upstream provider returned {e.status}: {e.message}'
    elif isinstance(e, aiohttp.ClientError):
        detail = str(e)
    elif isinstance(e, KeyError):
        missing = str(e).strip("'")
        if missing.lower() == 'state':
            detail = 'Missing state parameter in callback (session may have expired)'
        else:
            detail = f"Missing expected key '{missing}' in OAuth response"
    else:
        detail = str(e)

    detail = detail.replace('\n', ' ').strip()
    if not detail:
        detail = e.__class__.__name__

    message = f'OAuth callback failed: {detail}'
    return message[:197] + '...' if len(message) > 200 else message
