from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.config.webui_chat import BYPASS_ADMIN_ACCESS_CONTROL
from weai.constants import ERROR_MESSAGES
from weai.internal.db import get_async_session
from weai.models.access_grants import AccessGrants
from weai.models.tool_history import ToolHistories, tool_diff
from weai.models.tools import ToolForm, ToolModel, Tools
from weai.routers.tools.crud import _update_tool
from weai.utils.auth import get_verified_user

log = logging.getLogger(__name__)

router = APIRouter()


async def require_tool_history_access(id, user, db):
    resource = await Tools.get_tool_by_id(id, db=db)
    if not resource:
        raise HTTPException(404, 'Not found')
    if not (
        (user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL)
        or resource.user_id == user.id
        or await AccessGrants.has_access(
            user_id=user.id, resource_type='tool', resource_id=id, permission='write', db=db
        )
    ):
        raise HTTPException(401, ERROR_MESSAGES.ACCESS_PROHIBITED)
    return resource


async def require_tool_history_entry(id, history_id, db):
    entry = await ToolHistories.get_history_by_id(id, history_id, db=db)
    if not entry:
        raise HTTPException(404, 'Version not found')
    return entry


@router.get('/id/{id}/history')
async def get_tool_history(
    id: str, page: int = 1, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await require_tool_history_access(id, user, db)
    return await ToolHistories.get_history_by_tool_id(id, page, db=db)


@router.get('/id/{id}/history/diff')
async def get_tool_history_diff(
    id: str, from_id: str, to_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await require_tool_history_access(id, user, db)
    before = await require_tool_history_entry(id, from_id, db)
    after = await require_tool_history_entry(id, to_id, db)
    return tool_diff(before, after)


@router.get('/id/{id}/history/{history_id}')
async def get_tool_history_entry(
    id: str, history_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await require_tool_history_access(id, user, db)
    return await require_tool_history_entry(id, history_id, db)


@router.delete('/id/{id}/history/{history_id}')
async def delete_tool_history_entry(
    id: str, history_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await require_tool_history_access(id, user, db)
    if not await ToolHistories.delete_history_entry(id, history_id, db=db):
        raise HTTPException(404, 'Version not found')
    return True


class ToolVersionForm(BaseModel):
    version_id: str


@router.post('/id/{id}/update/version', response_model=ToolModel)
async def set_tool_production(
    request: Request,
    id: str,
    form_data: ToolVersionForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_tool_history_access(id, user, db)
    entry = await require_tool_history_entry(id, form_data.version_id, db)
    try:
        saved = ToolForm(id=id, **entry.snapshot)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return await _update_tool(request, id, saved, user, db, version_id=entry.id)
