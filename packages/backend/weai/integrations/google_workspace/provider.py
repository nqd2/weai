"""Fixed Google endpoints and verification of the identity and scope granted to this client."""

import secrets
import time

import httpx
import jwt

from .errors import GoogleWorkspaceConnectionError as ConnectionError
from .registry import (
    DRIVE_SCOPE,
    FULL_WORKSPACE_SCOPES,
    IDENTITY_SCOPES,
    SCOPE_PROFILE_DRIVE_FILE,
    SCOPE_PROFILE_FULL,
)

AUTHORIZATION_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
JWKS_URL = 'https://www.googleapis.com/oauth2/v3/certs'
IDENTITY_ALLOWED_SCOPES = {
    *IDENTITY_SCOPES.split(),
    'https://www.googleapis.com/auth/userinfo.email',
    'https://www.googleapis.com/auth/userinfo.profile',
}
ALLOWED_SCOPES = {
    DRIVE_SCOPE,
    *IDENTITY_ALLOWED_SCOPES,
}
ALLOWED_FULL_SCOPES = {
    *FULL_WORKSPACE_SCOPES,
    DRIVE_SCOPE,
    *IDENTITY_ALLOWED_SCOPES,
}


def validated_scopes(value, *, profile: str = SCOPE_PROFILE_DRIVE_FILE):
    scopes = set(value.split()) if isinstance(value, str) else set()
    if profile == SCOPE_PROFILE_FULL:
        required = set(FULL_WORKSPACE_SCOPES)
        if not required.issubset(scopes) or not scopes <= ALLOWED_FULL_SCOPES:
            raise ConnectionError(
                'scope_mismatch',
                'Reconnect Google Workspace to grant Drive, Docs, Sheets, Slides, and Gmail access.',
                403,
            )
        return sorted(scopes)
    if DRIVE_SCOPE not in scopes or not scopes <= ALLOWED_SCOPES:
        raise ConnectionError('scope_mismatch', 'Reconnect Google Workspace with access to selected files.', 403)
    return sorted(scopes)


class Google:
    def __init__(self, transport):
        self.transport = transport

    async def token(self, client_id, client_secret, **form):
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15) as client:
                response = await client.post(
                    TOKEN_URL, data=dict(form, client_id=client_id, client_secret=client_secret)
                )
            if response.status_code in (400, 401) and response.json().get('error') == 'invalid_grant':
                raise ConnectionError(
                    'invalid_grant', 'Google authorization expired or was revoked. Reconnect Google Workspace.', 401
                )
            response.raise_for_status()
            token = response.json()
            if (
                not isinstance(token.get('access_token'), str)
                or not token['access_token']
                or token.get('token_type', '').lower() != 'bearer'
                or int(token['expires_in']) <= 0
            ):
                raise ValueError('Invalid access token')
            token['expires_at'] = int(time.time()) + int(token['expires_in'])
            return token
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
            raise ConnectionError(
                'provider_unavailable', 'Google Workspace authorization is temporarily unavailable.', 503
            ) from None

    async def verified_identity(self, token, client_id, nonce):
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15) as client:
                response = await client.get(JWKS_URL)
                response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json())
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise ConnectionError(
                'provider_unavailable', 'Google identity verification is temporarily unavailable.', 503
            ) from None
        try:
            raw = token['id_token']
            kid = jwt.get_unverified_header(raw)['kid']
            claims = jwt.decode(
                raw,
                keys[kid].key,
                algorithms=['RS256'],
                audience=client_id,
                issuer=['https://accounts.google.com', 'accounts.google.com'],
                options={'require': ['exp', 'iat', 'iss', 'aud', 'sub', 'nonce']},
            )
            if (
                claims.get('azp', client_id) != client_id
                or (isinstance(claims['aud'], list) and len(claims['aud']) > 1 and 'azp' not in claims)
                or not secrets.compare_digest(claims['nonce'], nonce)
                or not claims['sub']
                or not isinstance(claims.get('email'), str)
                or not claims['email']
                or claims.get('email_verified') is not True
            ):
                raise ValueError('Invalid Google identity')
            return claims
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            raise ConnectionError('invalid_identity', 'Google could not verify the connected account.', 403) from None
