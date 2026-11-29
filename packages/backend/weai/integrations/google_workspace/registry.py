"""Google Workspace endpoints eligible for the shared credential."""

GOOGLE_WORKSPACE_TOOL_IDS = {
    'drive': 'google-drive',
    'docs': 'google-docs',
    'sheets': 'google-sheets',
    'slides': 'google-slides',
}
OFFICIAL_ENDPOINTS = {f'https://{service}mcp.googleapis.com/mcp/v1': service for service in GOOGLE_WORKSPACE_TOOL_IDS}
PROVIDER = 'mcp:google-workspace'
CALLBACK_PATH = '/oauth/clients/mcp:google-drive/callback'
DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.file'
IDENTITY_SCOPES = 'openid email profile'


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
