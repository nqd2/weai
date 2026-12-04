from __future__ import annotations

import logging
import re
import urllib
from dataclasses import dataclass, field
from functools import partialmethod
from typing import Literal, Optional

import aiohttp
from fastapi import HTTPException
from joserfc.jws import JWSRegistry
from mcp.shared.auth import OAuthClientMetadata as MCPOAuthClientMetadata
from mcp.shared.auth import OAuthMetadata

from weai.config.webui_chat import OAUTH_CLIENT_TIMEOUT
from weai.env import AIOHTTP_CLIENT_ALLOW_REDIRECTS, AIOHTTP_CLIENT_SESSION_SSL
from weai.integrations.google_workspace.registry import (
    CALLBACK_PATH,
    DRIVE_SCOPE,
    IDENTITY_SCOPES,
    PROVIDER as WORKSPACE_PROVIDER,
    configured_official_connection,
    official_google_service,
)
from weai.models.config import Config
from weai.retrieval.web.utils import assert_identity_encoding, get_ssrf_safe_session, validate_url
from weai.utils.json_codec import JSONCodec
from weai.utils.oauth.crypto import decrypt_data

log = logging.getLogger(__name__)

# Some IdPs put private params in ID token JOSE headers (CAS: client_id, CyberArk: app_id).
# Authlib exposes no way to pass a registry, so relax it globally; crit, alg and signature checks still apply.
JWSRegistry.__init__ = partialmethod(JWSRegistry.__init__, strict_check_header=False)


class OAuthClientMetadata(MCPOAuthClientMetadata):
    token_endpoint_auth_method: Literal['none', 'client_secret_basic', 'client_secret_post'] = 'client_secret_post'
    pass


OAuthResourceParameterMode = Literal['auto', 'include', 'omit']


class OAuthClientInformationFull(OAuthClientMetadata):
    issuer: Optional[str] = None  # URL of the OAuth server that issued this client
    resource: Optional[str] = None  # RFC 8707 resource indicator for JWT audience
    oauth_resource_parameter: OAuthResourceParameterMode = 'auto'

    client_id: str
    client_secret: str | None = None
    client_id_issued_at: int | None = None
    client_secret_expires_at: int | None = None

    server_metadata: Optional[OAuthMetadata] = None  # Fetched from the OAuth server


OAUTH_RESOURCE_PARAMETER_MODES = {'auto', 'include', 'omit'}


def get_parsed_and_base_url(server_url) -> tuple[urllib.parse.ParseResult, str]:
    parsed = urllib.parse.urlparse(server_url)
    base_url = f'{parsed.scheme}://{parsed.netloc}'
    return parsed, base_url


@dataclass
class ProtectedResourceMetadata:
    """RFC 9728 Protected Resource Metadata fields relevant to OAuth flows."""

    resource: str | None = None
    authorization_servers: list[str] = field(default_factory=list)
    scopes_supported: list[str] = field(default_factory=list)

    def get_discovery_urls(self, server_url: str) -> list[str]:
        """Build all candidate OAuth discovery URLs from this metadata and the server URL."""
        urls = []
        for auth_server in self.authorization_servers:
            urls.extend(_build_well_known_urls(auth_server.rstrip('/')))
        urls.extend(_build_well_known_urls(server_url))
        return urls


async def get_protected_resource_metadata(server_url: str) -> ProtectedResourceMetadata:
    """
    Fetch RFC 9728 Protected Resource Metadata from an MCP server.

    https://modelcontextprotocol.io/specification/2025-03-26/basic/authorization

    Returns:
        ProtectedResourceMetadata with the resource indicator (RFC 8707)
        and authorization server URLs discovered from the metadata document.
    """
    authorization_servers = []
    resource = None
    scopes = []
    try:
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.post(
                server_url,
                json={'jsonrpc': '2.0', 'method': 'initialize', 'params': {}, 'id': 1},
                headers={'Content-Type': 'application/json'},
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
            ) as response:
                # Discover Protected Resource Metadata regardless of HTTP status.
                # A 401 carries a WWW-Authenticate header pointing at the PRM, but
                # some MCP servers (e.g. Google's gmail/drive/calendar remote MCPs)
                # answer 200 to an anonymous `initialize`, so we must still fall
                # back to the RFC 9728 well-known URIs when there is no 401/header.
                resource_metadata_urls = []
                match = re.search(
                    r'resource_metadata=(?:"([^"]+)"|([^\s,]+))',
                    response.headers.get('WWW-Authenticate', ''),
                )
                if match:
                    resource_metadata_urls = [match.group(1) or match.group(2)]
                    log.debug('Found resource_metadata URL: %s', resource_metadata_urls[0])
                else:
                    # Fall back to well-known resource metadata URIs (RFC 9728 §4.2)
                    parsed, base_url = get_parsed_and_base_url(server_url)
                    if parsed.path and parsed.path != '/':
                        path = parsed.path.rstrip('/')
                        resource_metadata_urls.append(
                            urllib.parse.urljoin(base_url, f'/.well-known/oauth-protected-resource{path}')
                        )
                    resource_metadata_urls.append(
                        urllib.parse.urljoin(base_url, '/.well-known/oauth-protected-resource')
                    )
                    log.debug('No resource_metadata in header, trying well-known URIs: %s', resource_metadata_urls)

                # Fetch Protected Resource metadata from candidate URLs
                for resource_metadata_url in resource_metadata_urls:
                    try:
                        async with session.get(
                            resource_metadata_url, ssl=AIOHTTP_CLIENT_SESSION_SSL
                        ) as resource_response:
                            if resource_response.status == 200:
                                resource_metadata = await resource_response.json()

                                resource = resource_metadata.get('resource') or None
                                if resource:
                                    log.debug('Discovered resource indicator: %s', resource)

                                servers = resource_metadata.get('authorization_servers', [])
                                scopes = resource_metadata.get('scopes_supported', [])
                                if scopes:
                                    log.debug('Discovered resource scopes: %s', scopes)

                                if servers:
                                    authorization_servers = servers
                                    log.debug('Discovered authorization servers: %s', servers)
                                    break
                    except Exception as e:
                        log.debug('Failed to fetch resource metadata from %s: %s', resource_metadata_url, e)
                        continue
    except Exception as e:
        log.debug('MCP Protected Resource discovery failed: %s', e)

    return ProtectedResourceMetadata(
        resource=resource, authorization_servers=authorization_servers, scopes_supported=scopes
    )


def _build_well_known_urls(server_url: str) -> list[str]:
    """Build RFC 8414 / OIDC Discovery well-known URLs for a server URL."""
    parsed, base_url = get_parsed_and_base_url(server_url)
    urls = []

    if parsed.path and parsed.path != '/':
        path = parsed.path.rstrip('/')
        urls.extend(
            [
                urllib.parse.urljoin(base_url, f'/.well-known/oauth-authorization-server{path}'),
                urllib.parse.urljoin(base_url, f'/.well-known/openid-configuration{path}'),
                urllib.parse.urljoin(base_url, f'{path}/.well-known/openid-configuration'),
            ]
        )

    urls.extend(
        [
            urllib.parse.urljoin(base_url, '/.well-known/oauth-authorization-server'),
            urllib.parse.urljoin(base_url, '/.well-known/openid-configuration'),
        ]
    )

    return urls


async def get_discovery_urls(server_url) -> list[str]:
    """Convenience: get all OAuth discovery URLs for a server URL."""
    metadata = await get_protected_resource_metadata(server_url)
    return metadata.get_discovery_urls(server_url)


async def _get_oauth_server_metadata(
    server_url: str, resource_metadata: ProtectedResourceMetadata
) -> tuple[OAuthMetadata, str | None]:
    async with aiohttp.ClientSession(trust_env=True) as session:
        for url in resource_metadata.get_discovery_urls(server_url):
            async with session.get(url, ssl=AIOHTTP_CLIENT_SESSION_SSL) as response:
                if response.status != 200:
                    continue
                try:
                    return OAuthMetadata.model_validate(await response.json()), url
                except Exception as e:
                    log.error(f'Error parsing OAuth metadata from {url}: {e}')

    if resource_metadata.authorization_servers:
        raise ValueError(f'Could not discover the OAuth authorization server metadata for {server_url}')

    # MCP 2025-03-26 defines origin-level defaults for servers without discovery.
    _, base_url = get_parsed_and_base_url(server_url)
    return OAuthMetadata(
        issuer=base_url,
        authorization_endpoint=f'{base_url}/authorize',
        token_endpoint=f'{base_url}/token',
        registration_endpoint=f'{base_url}/register',
    ), None


# TODO: Some OAuth providers require Initial Access Tokens (IATs) for dynamic client registration.
# This is not currently supported.
async def get_oauth_client_info_with_dynamic_client_registration(
    request,
    client_id: str,
    oauth_server_url: str,
    oauth_server_key: Optional[str] = None,
    oauth_scope: str | None = None,
) -> OAuthClientInformationFull:
    try:
        weai_url = await Config.get('weai.url')
        redirect_base_url = (str(weai_url or request.base_url)).rstrip('/')

        oauth_client_metadata = OAuthClientMetadata(
            client_name='WeAI',
            redirect_uris=[f'{redirect_base_url}/oauth/clients/{client_id}/callback'],
            grant_types=['authorization_code', 'refresh_token'],
            response_types=['code'],
        )

        # Attempt to fetch OAuth server metadata to get registration endpoint & scopes
        resource_metadata = await get_protected_resource_metadata(oauth_server_url)
        resource = resource_metadata.resource

        # Prefer the resource-specific scopes from the Protected Resource Metadata
        # (RFC 9728) over the AS's full scopes_supported catalog, for least
        # privilege. Mirrors the static-credentials flow (#24690).
        scope_override = ' '.join(oauth_scope.replace(',', ' ').split()) if oauth_scope else None
        if scope_override:
            oauth_client_metadata.scope = scope_override
        elif resource_metadata.scopes_supported:
            oauth_client_metadata.scope = ' '.join(resource_metadata.scopes_supported)

        oauth_server_metadata, oauth_server_metadata_url = await _get_oauth_server_metadata(
            oauth_server_url, resource_metadata
        )
        if oauth_client_metadata.scope is None and oauth_server_metadata.scopes_supported is not None:
            oauth_client_metadata.scope = ' '.join(oauth_server_metadata.scopes_supported)

        if (
            oauth_server_metadata.token_endpoint_auth_methods_supported
            and oauth_client_metadata.token_endpoint_auth_method
            not in oauth_server_metadata.token_endpoint_auth_methods_supported
        ):
            oauth_client_metadata.token_endpoint_auth_method = (
                oauth_server_metadata.token_endpoint_auth_methods_supported[0]
            )

        registration_url = None
        if oauth_server_metadata.registration_endpoint:
            registration_url = str(oauth_server_metadata.registration_endpoint)
        else:
            _, base_url = get_parsed_and_base_url(oauth_server_url)
            registration_url = urllib.parse.urljoin(base_url, '/register')

        registration_data = oauth_client_metadata.model_dump(
            exclude_none=True,
            mode='json',
            by_alias=True,
        )

        # Perform dynamic client registration and return client info
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.post(
                registration_url, json=registration_data, ssl=AIOHTTP_CLIENT_SESSION_SSL
            ) as oauth_client_registration_response:
                try:
                    registration_response_json = await oauth_client_registration_response.json()

                    # The mcp package requires optional unset values to be None. If an empty string is passed, it gets validated and fails.
                    # This replaces all empty strings with None.
                    registration_response_json = {
                        k: (None if v == '' else v) for k, v in registration_response_json.items()
                    }
                    oauth_client_info = OAuthClientInformationFull.model_validate(
                        {
                            **registration_response_json,
                            # RFC 7591: the server may omit scope; keep the requested one.
                            'scope': registration_response_json.get('scope') or oauth_client_metadata.scope,
                            'issuer': oauth_server_metadata_url,
                            'server_metadata': oauth_server_metadata,
                            'resource': resource,
                        }
                    )
                    log.info(
                        'Dynamic client registration successful at %s, client_id: %s',
                        registration_url,
                        oauth_client_info.client_id,
                    )
                    return oauth_client_info
                except Exception as e:
                    error_text = None
                    try:
                        error_text = await oauth_client_registration_response.text()
                        log.error(
                            f'Dynamic client registration failed at {registration_url}: {oauth_client_registration_response.status} - {error_text}'
                        )
                    except Exception as e:
                        pass

                    log.error(f'Error parsing client registration response: {e}')
                    raise Exception(
                        f'Dynamic client registration failed: {error_text}'
                        if error_text
                        else 'Error parsing client registration response'
                    )
        raise Exception('Dynamic client registration failed')
    except Exception as e:
        log.error(f'Exception during dynamic client registration: {e}')
        raise e


async def get_oauth_client_info_with_static_credentials(
    request,
    client_id: str,
    oauth_server_url: str,
    oauth_client_id: str,
    oauth_client_secret: str,
    oauth_scope: str | None = None,
) -> OAuthClientInformationFull:
    """
    Build an OAuthClientInformationFull from user-provided static credentials.
    Performs server metadata discovery to resolve authorization/token endpoints,
    but skips dynamic client registration entirely.
    """
    try:
        weai_url = await Config.get('weai.url')
        redirect_base_url = (str(weai_url or request.base_url)).rstrip('/')
        redirect_uri = f'{redirect_base_url}/oauth/clients/{client_id}/callback'

        # Discover server metadata (authorization endpoint, token endpoint, scopes, etc.)
        resource_metadata = await get_protected_resource_metadata(oauth_server_url)
        resource = resource_metadata.resource
        oauth_server_metadata, oauth_server_metadata_url = await _get_oauth_server_metadata(
            oauth_server_url, resource_metadata
        )

        # Use scopes from the Protected Resource Metadata (RFC 9728) if available.
        # Unlike the Authorization Server's scopes_supported (which is a full catalog
        # of every scope the server can grant), the PRM scopes_supported represents
        # what this specific resource requires — making it safe to request them all.
        scope = (' '.join(oauth_scope.replace(',', ' ').split()) if oauth_scope else None) or (
            ' '.join(resource_metadata.scopes_supported) if resource_metadata.scopes_supported else None
        )

        # Determine token_endpoint_auth_method
        token_endpoint_auth_method = 'client_secret_post'
        if (
            oauth_server_metadata.token_endpoint_auth_methods_supported
            and token_endpoint_auth_method not in oauth_server_metadata.token_endpoint_auth_methods_supported
        ):
            # List order is no preference; prefer a method that sends the secret
            if 'client_secret_basic' in oauth_server_metadata.token_endpoint_auth_methods_supported:
                token_endpoint_auth_method = 'client_secret_basic'
            else:
                token_endpoint_auth_method = oauth_server_metadata.token_endpoint_auth_methods_supported[0]

        oauth_client_info = OAuthClientInformationFull(
            client_id=oauth_client_id,
            client_secret=oauth_client_secret,
            redirect_uris=[redirect_uri],
            grant_types=['authorization_code', 'refresh_token'],
            response_types=['code'],
            scope=scope,
            token_endpoint_auth_method=token_endpoint_auth_method,
            issuer=oauth_server_metadata_url,
            server_metadata=oauth_server_metadata,
            resource=resource,
        )

        log.info(
            'Static OAuth client info built for %s using metadata from %s', oauth_client_id, oauth_server_metadata_url
        )
        return oauth_client_info
    except Exception as e:
        log.error(f'Exception building static OAuth client info: {e}')
        raise e


def resolve_oauth_client_info(connection: dict) -> dict:
    """
    Decrypt OAuth client info from a tool server connection config.

    For oauth_2.1_static, overlays admin-provided credentials from
    info.oauth_client_id and info.oauth_client_secret onto the blob.
    """
    if official_google_service(connection):
        return {}  # Loaded from the canonical sign-in client by recover_oauth_client_metadata.
    info = connection.get('info') or {}
    data = decrypt_data(info.get('oauth_client_info', ''))

    if connection.get('auth_type') == 'oauth_2.1_static':
        if info.get('oauth_client_id') and info.get('oauth_client_secret'):
            data['client_id'] = info['oauth_client_id']
            data['client_secret'] = info['oauth_client_secret']

    return data


def normalize_oauth_resource_parameter(value: str | None) -> OAuthResourceParameterMode:
    if value in OAUTH_RESOURCE_PARAMETER_MODES:
        return value
    return 'auto'


def get_connection_oauth_resource_parameter(connection: dict) -> OAuthResourceParameterMode:
    info = connection.get('info') or {}
    config = connection.get('config') or {}
    return normalize_oauth_resource_parameter(
        info.get('oauth_resource_parameter') or config.get('oauth_resource_parameter')
    )


def apply_connection_oauth_options(connection: dict, oauth_client_info: dict) -> dict:
    if official_google_service(connection):
        return {**oauth_client_info, 'scope': f'{IDENTITY_SCOPES} {DRIVE_SCOPE}', 'oauth_resource_parameter': 'omit'}
    info = connection.get('info') or {}
    config = connection.get('config') or {}
    oauth_scope = info.get('oauth_scope') or config.get('oauth_scope')
    oauth_scope = ' '.join(oauth_scope.replace(',', ' ').split()) if oauth_scope else None

    options = {
        **oauth_client_info,
        'oauth_resource_parameter': get_connection_oauth_resource_parameter(connection),
    }
    if oauth_scope:
        options['scope'] = oauth_scope
    return options


def scope_has_resource_indicator(scope: str | None) -> bool:
    if not scope:
        return False
    return any(scope_value.startswith(('https://', 'http://', 'api://')) for scope_value in scope.split())


def should_send_oauth_resource(client_info: OAuthClientInformationFull | None) -> bool:
    if not client_info or not client_info.resource:
        return False

    mode = normalize_oauth_resource_parameter(client_info.oauth_resource_parameter)
    if mode == 'omit':
        return False
    if mode == 'include':
        return True

    return not scope_has_resource_indicator(client_info.scope)


def uses_google_authorization_server(client_info: OAuthClientInformationFull) -> bool:
    server_metadata = client_info.server_metadata
    return server_metadata is not None and server_metadata.authorization_endpoint.host == 'accounts.google.com'


def build_oauth_request_params(client_info: OAuthClientInformationFull | None) -> dict:
    if not client_info:
        return {}

    params = {}
    if client_info.scope:
        params['scope'] = client_info.scope
    if should_send_oauth_resource(client_info):
        params['resource'] = client_info.resource
    # Google only issues a refresh token for offline access, and only re-issues it on a fresh consent.
    if uses_google_authorization_server(client_info):
        params['access_type'] = 'offline'
        params['prompt'] = 'consent'
    return params


async def recover_oauth_client_metadata(connection: dict, oauth_client_info: dict) -> dict:
    if official_google_service(connection):
        from weai.integrations.google_workspace.provider import AUTHORIZATION_URL, TOKEN_URL
        from weai.integrations.google_workspace.service import google_client_settings

        settings, client_id, secret = await google_client_settings()
        parsed = urllib.parse.urlsplit(settings.get('oauth.google.redirect_uri') or settings.get('weai.url') or '')
        redirect_uris = [f'{parsed.scheme}://{parsed.netloc}{CALLBACK_PATH}'] if parsed.netloc else None
        return {
            'client_id': client_id, 'client_secret': secret, 'redirect_uris': redirect_uris,
            'scope': f'{IDENTITY_SCOPES} {DRIVE_SCOPE}', 'resource': connection['url'],
            'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code'],
            'server_metadata': {'issuer': 'https://accounts.google.com', 'authorization_endpoint': AUTHORIZATION_URL,
                                'token_endpoint': TOKEN_URL, 'code_challenge_methods_supported': ['S256']},
        }
    if oauth_client_info.get('scope') and oauth_client_info.get('resource'):
        return oauth_client_info

    server_url = connection.get('url')
    if not server_url:
        return oauth_client_info

    try:
        resource_metadata = await get_protected_resource_metadata(server_url)
    except Exception as e:
        log.debug('Unable to recover OAuth metadata for %s: %s', server_url, e)
        return oauth_client_info

    recovered = {**oauth_client_info}
    if not recovered.get('scope') and resource_metadata.scopes_supported:
        recovered['scope'] = ' '.join(resource_metadata.scopes_supported)
        log.info('Recovered OAuth scopes for %s from protected resource metadata', server_url)

    if not recovered.get('resource') and resource_metadata.resource:
        recovered['resource'] = resource_metadata.resource

    return recovered
