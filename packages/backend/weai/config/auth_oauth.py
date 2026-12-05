"""Auth oauth configuration and operations."""

from __future__ import annotations

import os
from authlib.integrations.starlette_client import OAuth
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
from weai.models.config import Config
from weai.utils.json_codec import JSONCodec



ENABLE_API_KEYS = os.getenv('ENABLE_API_KEYS', 'False').lower() == 'true'


ENABLE_MFA = os.getenv('ENABLE_MFA', 'False').lower() == 'true'


MFA_ALLOW_OAUTH_BYPASS = os.getenv('MFA_ALLOW_OAUTH_BYPASS', 'False').lower() == 'true'


MFA_ALLOW_TRUSTED_HEADER_BYPASS = os.getenv('MFA_ALLOW_TRUSTED_HEADER_BYPASS', 'False').lower() == 'true'


ENABLE_API_KEYS_ENDPOINT_RESTRICTIONS = (
    os.getenv(
        'ENABLE_API_KEYS_ENDPOINT_RESTRICTIONS',
        os.getenv('ENABLE_API_KEY_ENDPOINT_RESTRICTIONS', 'False'),
    ).lower()
    == 'true'
)


API_KEYS_ALLOWED_ENDPOINTS = os.getenv('API_KEYS_ALLOWED_ENDPOINTS', os.getenv('API_KEY_ALLOWED_ENDPOINTS', ''))


JWT_EXPIRES_IN = os.getenv('JWT_EXPIRES_IN', '4w')


if JWT_EXPIRES_IN == '-1':
    log.warning(
        "⚠️  SECURITY WARNING: JWT_EXPIRES_IN is set to '-1'\n"
        '    See: https://docs.openwebui.com/reference/env-configuration\n'
    )


ENABLE_OAUTH = os.getenv('ENABLE_OAUTH', 'True').lower() == 'true'


ENABLE_OAUTH_SIGNUP = os.getenv('ENABLE_OAUTH_SIGNUP', 'False').lower() == 'true'


OAUTH_AUTO_REDIRECT = os.getenv('OAUTH_AUTO_REDIRECT', 'False').lower() == 'true'


OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE = os.getenv('OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE', 'False').lower() == 'true'


OAUTH_MERGE_ACCOUNTS_BY_EMAIL = os.getenv('OAUTH_MERGE_ACCOUNTS_BY_EMAIL', 'False').lower() == 'true'


OAUTH_PROVIDERS = {}


GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '')


GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '')


GOOGLE_OAUTH_SCOPE = 'openid email profile'


GOOGLE_REDIRECT_URI = os.getenv('GOOGLE_REDIRECT_URI', '')


GOOGLE_OAUTH_AUTHORIZE_PARAMS = {}


_google_oauth_authorize_params = os.getenv('GOOGLE_OAUTH_AUTHORIZE_PARAMS', '')


if _google_oauth_authorize_params:
    try:
        _parsed = JSONCodec.loads(_google_oauth_authorize_params)
        if isinstance(_parsed, dict):
            GOOGLE_OAUTH_AUTHORIZE_PARAMS = _parsed
        else:
            log.warning('GOOGLE_OAUTH_AUTHORIZE_PARAMS must be a JSON object, ignoring')
    except (JSONCodec.JSONDecodeError, TypeError):
        log.warning('GOOGLE_OAUTH_AUTHORIZE_PARAMS is not valid JSON, ignoring')


OAUTH_TIMEOUT = os.getenv('OAUTH_TIMEOUT', '')


OAUTH_CODE_CHALLENGE_METHOD = os.getenv('OAUTH_CODE_CHALLENGE_METHOD', None)


OAUTH_SUB_CLAIM = os.getenv('OAUTH_SUB_CLAIM', None)


OAUTH_USERNAME_CLAIM = os.getenv('OAUTH_USERNAME_CLAIM', 'name')


OAUTH_PICTURE_CLAIM = os.getenv('OAUTH_PICTURE_CLAIM', 'picture')


OAUTH_EMAIL_CLAIM = os.getenv('OAUTH_EMAIL_CLAIM', 'email')


OAUTH_GROUPS_CLAIM = os.getenv('OAUTH_GROUPS_CLAIM', os.getenv('OAUTH_GROUP_CLAIM', 'groups'))


ENABLE_OAUTH_ROLE_MANAGEMENT = os.getenv('ENABLE_OAUTH_ROLE_MANAGEMENT', 'False').lower() == 'true'


ENABLE_OAUTH_GROUP_MANAGEMENT = os.getenv('ENABLE_OAUTH_GROUP_MANAGEMENT', 'False').lower() == 'true'


ENABLE_OAUTH_GROUP_CREATION = os.getenv('ENABLE_OAUTH_GROUP_CREATION', 'False').lower() == 'true'


oauth_group_default_share = os.getenv('OAUTH_GROUP_DEFAULT_SHARE', 'true').strip().lower()


OAUTH_GROUP_DEFAULT_SHARE = 'members' if oauth_group_default_share == 'members' else oauth_group_default_share == 'true'


OAUTH_BLOCKED_GROUPS = os.getenv('OAUTH_BLOCKED_GROUPS', '[]')


OAUTH_GROUPS_SEPARATOR = os.getenv('OAUTH_GROUPS_SEPARATOR', ';')


OAUTH_ROLES_CLAIM = os.getenv('OAUTH_ROLES_CLAIM', 'roles')


OAUTH_ROLES_SEPARATOR = os.getenv('OAUTH_ROLES_SEPARATOR', ',')


OAUTH_ALLOWED_ROLES = [
    role.strip()
    for role in os.getenv('OAUTH_ALLOWED_ROLES', f'user{OAUTH_ROLES_SEPARATOR}admin').split(OAUTH_ROLES_SEPARATOR)
    if role
]


OAUTH_ADMIN_ROLES = [
    role.strip() for role in os.getenv('OAUTH_ADMIN_ROLES', 'admin').split(OAUTH_ROLES_SEPARATOR) if role
]


OAUTH_ALLOWED_DOMAINS = [domain.strip() for domain in os.getenv('OAUTH_ALLOWED_DOMAINS', '*').split(',')]


OAUTH_UPDATE_PICTURE_ON_LOGIN = os.getenv('OAUTH_UPDATE_PICTURE_ON_LOGIN', 'False').lower() == 'true'


OAUTH_UPDATE_NAME_ON_LOGIN = os.getenv('OAUTH_UPDATE_NAME_ON_LOGIN', 'False').lower() == 'true'


OAUTH_UPDATE_EMAIL_ON_LOGIN = os.getenv('OAUTH_UPDATE_EMAIL_ON_LOGIN', 'False').lower() == 'true'


OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID = (
    os.getenv('OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID', 'False').lower() == 'true'
)


OAUTH_AUDIENCE = os.getenv('OAUTH_AUDIENCE', '')


OAUTH_AUTHORIZE_PARAMS = {}


_oauth_authorize_params = os.getenv('OAUTH_AUTHORIZE_PARAMS', '')


if _oauth_authorize_params:
    try:
        _parsed = JSONCodec.loads(_oauth_authorize_params)
        if isinstance(_parsed, dict):
            OAUTH_AUTHORIZE_PARAMS = _parsed
        else:
            log.warning('OAUTH_AUTHORIZE_PARAMS must be a JSON object, ignoring')
    except (JSONCodec.JSONDecodeError, TypeError):
        log.warning('OAUTH_AUTHORIZE_PARAMS is not valid JSON, ignoring')


def oauth_client_kwargs(scope: str, timeout: int | str | None, code_challenge_method: str | None, **kwargs):
    client_kwargs = {
        'scope': scope,
        **kwargs,
        **({'timeout': int(timeout)} if timeout else {}),
    }

    if code_challenge_method == 'S256':
        client_kwargs['code_challenge_method'] = 'S256'
    elif code_challenge_method:
        raise ValueError(
            'Code challenge methods other than "%s" not supported. Given: "%s"' % ('S256', code_challenge_method)
        )

    return client_kwargs


async def load_oauth_providers():
    """Register the single supported external sign-in provider."""
    config = await Config.get_namespace('oauth')
    OAUTH_PROVIDERS.clear()
    google_client_id = config.get('oauth.google.client_id')
    google_client_secret = config.get('oauth.google.client_secret')
    if not (google_client_id and google_client_secret):
        return

    def google_oauth_register(oauth: OAuth):
        return oauth.register(
            name='google',
            client_id=google_client_id,
            client_secret=google_client_secret,
            server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
            client_kwargs=oauth_client_kwargs(
                GOOGLE_OAUTH_SCOPE,
                config.get('oauth.timeout'),
                config.get('oauth.code_challenge_method'),
            ),
            redirect_uri=config.get('oauth.google.redirect_uri'),
            **({'authorize_params': GOOGLE_OAUTH_AUTHORIZE_PARAMS} if GOOGLE_OAUTH_AUTHORIZE_PARAMS else {}),
        )

    OAUTH_PROVIDERS['google'] = {'register': google_oauth_register}
