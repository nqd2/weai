"""Google Workspace endpoints and CLI service registry eligible for the shared credential."""

from __future__ import annotations

import os
import re
from typing import Any

GOOGLE_WORKSPACE_TOOL_IDS = {
    'drive': 'google-drive',
    'docs': 'google-docs',
    'sheets': 'google-sheets',
    'slides': 'google-slides',
}
OFFICIAL_ENDPOINTS = {f'https://{service}mcp.googleapis.com/mcp/v1': service for service in GOOGLE_WORKSPACE_TOOL_IDS}
PROVIDER = 'mcp:google-workspace'
CALLBACK_PATH = '/oauth/clients/mcp:google-drive/callback'

IDENTITY_SCOPES = 'openid email profile'
DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.file'

SCOPE_PROFILE_DRIVE_FILE = 'drive_file'
SCOPE_PROFILE_FULL = 'full'
VALID_SCOPE_PROFILES = frozenset({SCOPE_PROFILE_DRIVE_FILE, SCOPE_PROFILE_FULL})

FULL_WORKSPACE_SCOPES = (
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/documents',
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/presentations',
    'https://www.googleapis.com/auth/gmail.modify',
    'https://www.googleapis.com/auth/gmail.compose',
    'https://www.googleapis.com/auth/gmail.send',
)

GOOGLE_WORKSPACE_CLI_SERVICES: dict[str, dict[str, Any]] = {
    'gdrive': {
        'cli': 'gdrive',
        'service': 'drive',
        'tool_id': 'server:gworkspace:gdrive',
        'client_id': 'gworkspace:gdrive',
        'target_url': 'cli://google-workspace/gdrive',
        'name': 'Google Drive',
        'description': 'Browse, search, upload, download, export, comment on, and manage Drive files and folders.',
        'required_scopes': ('https://www.googleapis.com/auth/drive',),
        'drive_file_compatible': True,
        'mime_types': (),
    },
    'gdocs': {
        'cli': 'gdocs',
        'service': 'docs',
        'tool_id': 'server:gworkspace:gdocs',
        'client_id': 'gworkspace:gdocs',
        'target_url': 'cli://google-workspace/gdocs',
        'name': 'Google Docs',
        'description': 'Read, create, edit, format, comment on, and sync Markdown with Google Docs.',
        'required_scopes': (
            'https://www.googleapis.com/auth/documents',
            'https://www.googleapis.com/auth/drive',
        ),
        'drive_file_compatible': True,
        'mime_types': ('application/vnd.google-apps.document',),
    },
    'gsheets': {
        'cli': 'gsheets',
        'service': 'sheets',
        'tool_id': 'server:gworkspace:gsheets',
        'client_id': 'gworkspace:gsheets',
        'target_url': 'cli://google-workspace/gsheets',
        'name': 'Google Sheets',
        'description': 'Read, write, format, formula-fill, chart, pivot, and export Google Sheets spreadsheets.',
        'required_scopes': (
            'https://www.googleapis.com/auth/spreadsheets',
            'https://www.googleapis.com/auth/drive',
        ),
        'drive_file_compatible': True,
        'mime_types': ('application/vnd.google-apps.spreadsheet',),
    },
    'gslides': {
        'cli': 'gslides',
        'service': 'slides',
        'tool_id': 'server:gworkspace:gslides',
        'client_id': 'gworkspace:gslides',
        'target_url': 'cli://google-workspace/gslides',
        'name': 'Google Slides',
        'description': 'Read, create, design with batch layouts, update, and export Google Slides presentations.',
        'required_scopes': (
            'https://www.googleapis.com/auth/presentations',
            'https://www.googleapis.com/auth/drive',
        ),
        'drive_file_compatible': True,
        'mime_types': ('application/vnd.google-apps.presentation',),
    },
    'gmail': {
        'cli': 'gmail',
        'service': 'gmail',
        'tool_id': 'server:gworkspace:gmail',
        'client_id': 'gworkspace:gmail',
        'target_url': 'cli://google-workspace/gmail',
        'name': 'Gmail',
        'description': 'Search, read, draft, send, reply, forward, label, and manage Gmail messages and threads.',
        'required_scopes': (
            'https://www.googleapis.com/auth/gmail.modify',
            'https://www.googleapis.com/auth/gmail.compose',
            'https://www.googleapis.com/auth/gmail.send',
        ),
        'drive_file_compatible': False,
        'mime_types': (),
    },
}

CLI_SERVICE_NAMES = tuple(GOOGLE_WORKSPACE_CLI_SERVICES.keys())
CLI_TOOL_ID_TO_NAME = {meta['tool_id']: cli for cli, meta in GOOGLE_WORKSPACE_CLI_SERVICES.items()}
CLI_CLIENT_ID_TO_NAME = {meta['client_id']: cli for cli, meta in GOOGLE_WORKSPACE_CLI_SERVICES.items()}
CLI_TARGET_URL_TO_NAME = {meta['target_url']: cli for cli, meta in GOOGLE_WORKSPACE_CLI_SERVICES.items()}


def default_cli_services_config() -> dict[str, dict[str, Any]]:
    return {
        cli: {'enable': True, 'access_grants': []}
        for cli in CLI_SERVICE_NAMES
    }


def normalize_cli_services_config(raw: Any) -> dict[str, dict[str, Any]]:
    defaults = default_cli_services_config()
    if not isinstance(raw, dict):
        return defaults
    normalized: dict[str, dict[str, Any]] = {}
    for cli in CLI_SERVICE_NAMES:
        entry = raw.get(cli)
        if not isinstance(entry, dict):
            normalized[cli] = defaults[cli]
            continue
        grants = entry.get('access_grants')
        normalized[cli] = {
            'enable': bool(entry.get('enable', True)),
            'access_grants': list(grants) if isinstance(grants, list) else [],
        }
    return normalized


def cli_name_from_tool_id(tool_id: str | None) -> str | None:
    if not isinstance(tool_id, str):
        return None
    return CLI_TOOL_ID_TO_NAME.get(tool_id)


def cli_name_from_client_id(client_id: str | None) -> str | None:
    if not isinstance(client_id, str):
        return None
    return CLI_CLIENT_ID_TO_NAME.get(client_id)


def cli_name_from_target_url(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    return CLI_TARGET_URL_TO_NAME.get(url)


def scopes_for_profile(profile: str) -> tuple[str, ...]:
    if profile == SCOPE_PROFILE_FULL:
        return FULL_WORKSPACE_SCOPES
    return (DRIVE_SCOPE,)


def requested_scope_string(profile: str) -> str:
    return ' '.join([IDENTITY_SCOPES, *scopes_for_profile(profile)])


def granted_scopes_cover_cli(scopes: list[str] | set[str] | tuple[str, ...], cli: str, *, profile: str) -> bool:
    meta = GOOGLE_WORKSPACE_CLI_SERVICES.get(cli)
    if not meta:
        return False
    granted = set(scopes or ())
    if profile == SCOPE_PROFILE_DRIVE_FILE:
        return bool(meta['drive_file_compatible']) and DRIVE_SCOPE in granted
    return set(meta['required_scopes']).issubset(granted)


async def active_scope_profile(*, db=None) -> str:
    from weai.models.config import Config

    env_profile = (os.getenv('GOOGLE_WORKSPACE_SCOPE_PROFILE') or '').strip().lower()
    configured = await Config.get('google_workspace.cli.scope_profile', None, db=db)
    if isinstance(configured, str) and configured.strip().lower() in VALID_SCOPE_PROFILES:
        return configured.strip().lower()
    if env_profile in VALID_SCOPE_PROFILES:
        return env_profile
    cli_enabled = await Config.get('google_workspace.cli.enable', False, db=db)
    if cli_enabled:
        return SCOPE_PROFILE_FULL
    return SCOPE_PROFILE_DRIVE_FILE


async def configured_cli_service(cli_or_client_id: str, *, db=None) -> dict[str, Any] | None:
    """Return a connection-shaped dict for an enabled Google Workspace CLI service, or None."""
    from weai.models.config import Config

    cli = cli_or_client_id
    if cli.startswith('gworkspace:'):
        cli = cli_name_from_client_id(cli) or ''
    elif cli.startswith('server:gworkspace:'):
        cli = cli_name_from_tool_id(cli) or ''
    if cli not in GOOGLE_WORKSPACE_CLI_SERVICES:
        return None
    if not await Config.get('google_workspace.cli.enable', False, db=db):
        return None
    services = normalize_cli_services_config(await Config.get('google_workspace.cli.services', None, db=db))
    entry = services.get(cli)
    if not entry or not entry.get('enable'):
        return None
    meta = GOOGLE_WORKSPACE_CLI_SERVICES[cli]
    return {
        'type': 'gworkspace',
        'cli': cli,
        'service': meta['service'],
        'url': meta['target_url'],
        'info': {
            'id': cli,
            'name': meta['name'],
            'description': meta['description'],
        },
        'config': {
            'enable': True,
            'access_grants': entry.get('access_grants', []),
        },
    }


def official_google_service(connection: dict) -> str | None:
    if not isinstance(connection, dict) or connection.get('type') != 'mcp':
        return None
    url = connection.get('url')
    return OFFICIAL_ENDPOINTS.get(url) if isinstance(url, str) else None


async def configured_official_connection(client_id: str, *, db=None):
    """A bare client id identifies a destination only when its configuration is unambiguous."""
    from weai.models.config import Config

    if not client_id.startswith('mcp:') or client_id == PROVIDER:
        return None
    connections = await Config.get('tool_server.connections', [], db=db) or []
    matches = [
        c
        for c in connections
        if c.get('type') == 'mcp' and client_id == 'mcp:' + str((c.get('info') or {}).get('id', '')).split(':')[-1]
    ]
    if len(matches) == 1 and official_google_service(matches[0]):
        return matches[0]
    return None


_MIME_TO_CLIS: dict[str, tuple[str, ...]] = {
    'application/vnd.google-apps.spreadsheet': ('gsheets', 'gdrive'),
    'application/vnd.google-apps.document': ('gdocs', 'gdrive'),
    'application/vnd.google-apps.presentation': ('gslides', 'gdrive'),
}
_URL_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r'https?://docs\.google\.com/spreadsheets/', re.IGNORECASE), ('gsheets', 'gdrive')),
    (re.compile(r'https?://docs\.google\.com/document/', re.IGNORECASE), ('gdocs', 'gdrive')),
    (re.compile(r'https?://docs\.google\.com/presentation/', re.IGNORECASE), ('gslides', 'gdrive')),
    (re.compile(r'https?://drive\.google\.com/', re.IGNORECASE), ('gdrive',)),
    (re.compile(r'https?://mail\.google\.com/', re.IGNORECASE), ('gmail',)),
)


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ''
    content = message.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(part.get('text', ''))
            for part in content
            if isinstance(part, dict) and part.get('type') in {'text', 'input_text'}
        ]
        return ' '.join(parts)
    return ''


def _clis_from_urls(text: str) -> list[str]:
    matched: list[str] = []
    if not text:
        return matched
    for pattern, clis in _URL_PATTERNS:
        if pattern.search(text):
            matched.extend(clis)
    return matched


def _clis_from_file(item: Any) -> list[str]:
    if not isinstance(item, dict):
        return []
    mime = str(item.get('mime_type') or item.get('mimeType') or item.get('content_type') or '').strip()
    if mime in _MIME_TO_CLIS:
        return list(_MIME_TO_CLIS[mime])
    found = _clis_from_urls(str(item.get('url') or ''))
    if not found and (item.get('type') == 'drive_file' or item.get('drive_file_id')):
        found.append('gdrive')
    return found


def detect_google_workspace_cli_ids(
    files: list[dict[str, Any]] | None = None,
    messages: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Infer required `server:gworkspace:*` tool IDs from Drive attachments and Workspace URLs."""
    ordered: list[str] = []

    def _extend_clis(clis: list[str]) -> None:
        for cli in clis:
            tool_id = f'server:gworkspace:{cli}'
            if tool_id not in ordered:
                ordered.append(tool_id)

    for item in files or []:
        _extend_clis(_clis_from_file(item))

    latest_user_text = next(
        (_message_text(m) for m in reversed(messages or []) if isinstance(m, dict) and m.get('role') == 'user'),
        '',
    )
    _extend_clis(_clis_from_urls(latest_user_text))
    return ordered
