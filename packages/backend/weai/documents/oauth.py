"""Document consumers use the shared per-user Workspace credential authority."""
from weai.integrations.google_workspace import get_google_workspace_service


async def access_token_for(db, user_id: str) -> str:
    grant = await get_google_workspace_service().get_access_token(user_id)
    return grant['access_token']
