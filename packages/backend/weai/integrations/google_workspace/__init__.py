from .errors import GoogleWorkspaceConnectionError
from .registry import (
    CLI_SERVICE_NAMES,
    GOOGLE_WORKSPACE_CLI_SERVICES,
    GOOGLE_WORKSPACE_TOOL_IDS,
    OFFICIAL_ENDPOINTS,
    SCOPE_PROFILE_DRIVE_FILE,
    SCOPE_PROFILE_FULL,
    active_scope_profile,
    cli_name_from_client_id,
    cli_name_from_target_url,
    cli_name_from_tool_id,
    configured_cli_service,
    default_cli_services_config,
    detect_google_workspace_cli_ids,
    granted_scopes_cover_cli,
    normalize_cli_services_config,
    official_google_service,
)

__all__ = [
    'CLI_SERVICE_NAMES',
    'GOOGLE_WORKSPACE_CLI_SERVICES',
    'GOOGLE_WORKSPACE_TOOL_IDS',
    'GoogleWorkspaceConnectionError',
    'GoogleWorkspaceConnectionService',
    'OFFICIAL_ENDPOINTS',
    'SCOPE_PROFILE_DRIVE_FILE',
    'SCOPE_PROFILE_FULL',
    'active_scope_profile',
    'cli_name_from_client_id',
    'cli_name_from_target_url',
    'cli_name_from_tool_id',
    'configured_cli_service',
    'default_cli_services_config',
    'detect_google_workspace_cli_ids',
    'get_google_workspace_service',
    'granted_scopes_cover_cli',
    'normalize_cli_services_config',
    'official_google_service',
]


def get_google_workspace_service():
    from . import service

    return service.get_google_workspace_service()


def __getattr__(name):
    if name == 'GoogleWorkspaceConnectionService':
        from . import service

        return getattr(service, name)
    raise AttributeError(name)
