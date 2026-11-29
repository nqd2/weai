from .errors import GoogleWorkspaceConnectionError
from .registry import GOOGLE_WORKSPACE_TOOL_IDS, official_google_service

__all__ = [
    'GoogleWorkspaceConnectionError',
    'GoogleWorkspaceConnectionService',
    'get_google_workspace_service',
    'GOOGLE_WORKSPACE_TOOL_IDS',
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
