from __future__ import annotations

import base64
import io
import logging
from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from weai.config.webui_chat import DEFAULT_USER_PERMISSIONS
from weai.constants import ERROR_MESSAGES
from weai.env import ENABLE_PROFILE_IMAGE_URL_FORWARDING, PROFILE_IMAGE_ALLOWED_MIME_TYPES, STATIC_DIR
from weai.events.bus import publish_event
from weai.events.catalog import EVENTS
from weai.internal.db import get_async_session
from weai.model_routing.tier_service import PlanSnapshot, tier_repository
from weai.models.access_grants import AccessGrants
from weai.models.auths import ApiKey, Auths
from weai.models.config import Config
from weai.models.groups import Groups
from weai.models.knowledge import Knowledges
from weai.models.models import Models
from weai.models.oauth_sessions import OAuthSessions
from weai.models.tools import Tools
from weai.models.users import (
    AdminUserResponse,
    InterfaceSettings,
    UserGroupIdsListResponse,
    UserGroupIdsModel,
    UserInfoListResponse,
    UserInfoResponse,
    UserModel,
    Users,
    UserSettings,
    UserStatus,
    UserUpdateForm,
)
from weai.routers import users_analytics
from weai.routers.users_schemas import (
    AccessGrantsPermissions,
    ChatPermissions,
    FeaturesPermissions,
    SettingsPermissions,
    SharingPermissions,
    UserActiveResponse,
    UserPermissions,
    UserVariablesForm,
    UserVariablesResponse,
    WorkspacePermissions,
)
from weai.utils.access_control import fill_missing_permissions, get_permissions, has_permission
from weai.utils.auth import (
    create_api_key,
    get_admin_user,
    get_password_hash,
    get_verified_user,
    revoke_user_tokens,
    validate_password,
)
from weai.utils.chat_variables import ChatVariablesError, normalize_user_variables, validate_user_variables

log = logging.getLogger(__name__)

router = APIRouter()
router.include_router(users_analytics.router)


def merge_user_ui_settings(defaults: dict, settings: dict) -> dict:
    merged = dict(defaults)
    for key, value in settings.items():
        if value is None:
            continue

        default_value = merged.get(key)
        merged[key] = (
            merge_user_ui_settings(default_value, value)
            if isinstance(default_value, dict) and isinstance(value, dict)
            else value
        )
    return merged


# Get Users


PAGE_ITEM_COUNT = 30


@router.get('/', response_model=UserGroupIdsListResponse)
async def get_users(
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    page: int | None = 1,
    user=Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    limit = PAGE_ITEM_COUNT

    page = max(1, page)
    skip = (page - 1) * limit

    filter = {}
    if query:
        filter['query'] = query

    result = await Users.get_users(
        filter=filter,
        sort={'order_by': order_by, 'direction': direction},
        skip=skip,
        limit=limit,
        db=db,
    )

    users = result['users']
    total = result['total']

    # Fetch groups and plans for all users in batch queries to avoid N+1
    user_ids = [user.id for user in users]
    user_groups = await Groups.get_groups_by_member_ids(user_ids, db=db)
    user_plans = await tier_repository.get_plans_by_user_ids(user_ids, db=db)

    return {
        'users': [
            UserGroupIdsModel(
                **{
                    **user.model_dump(),
                    'group_ids': [group.id for group in user_groups.get(user.id, [])],
                    'tier': user_plans.get(user.id, PlanSnapshot('free', None)).tier,
                    'monthly_request_limit': user_plans.get(user.id, PlanSnapshot('free', None)).monthly_request_limit,
                    'admin_system_prompt': user.admin_system_prompt,
                }
            )
            for user in users
        ],
        'total': total,
    }


@router.get('/all', response_model=UserInfoListResponse)
async def get_all_users(
    user=Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await Users.get_users(db=db)


@router.get('/search', response_model=UserInfoListResponse)
async def search_users(
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    page: int | None = 1,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    limit = PAGE_ITEM_COUNT

    page = max(1, page)
    skip = (page - 1) * limit

    filter = {}
    if query:
        filter['query'] = query

    return await Users.get_users(
        filter=filter,
        sort={'order_by': order_by, 'direction': direction},
        skip=skip,
        limit=limit,
        db=db,
    )


# User Groups


@router.get('/groups')
async def get_user_groups(
    include_inherited: bool = False, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    return await user_groups_response(user.id, include_inherited, db)


# User Permissions


@router.get('/permissions')
async def get_user_permissisions(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    user_permissions = await get_permissions(user.id, await Config.get('user.permissions'), db=db)

    return user_permissions


@router.get('/default/permissions', response_model=UserPermissions)
async def get_default_user_permissions(request: Request, user=Depends(get_admin_user)):
    user_permissions = fill_missing_permissions(
        deepcopy(await Config.get('user.permissions') or {}), DEFAULT_USER_PERMISSIONS
    )
    return {
        'workspace': WorkspacePermissions(**user_permissions.get('workspace', {})),
        'sharing': SharingPermissions(**user_permissions.get('sharing', {})),
        'access_grants': AccessGrantsPermissions(**user_permissions.get('access_grants', {})),
        'chat': ChatPermissions(**user_permissions.get('chat', {})),
        'features': FeaturesPermissions(**user_permissions.get('features', {})),
        'settings': SettingsPermissions(**user_permissions.get('settings', {})),
    }


@router.post('/default/permissions')
async def update_default_user_permissions(request: Request, form_data: UserPermissions, user=Depends(get_admin_user)):
    user_permissions = form_data.model_dump(by_alias=True)
    await Config.upsert({'user.permissions': user_permissions})
    import weai.socket.server as _socket_server

    try:
        await _socket_server.sio.emit('access:updated', {})
    except Exception:
        log.exception('Unable to refresh default user permissions')
    await publish_event(
        request,
        EVENTS.USER_PERMISSIONS_UPDATED,
        actor=user,
        subject_id='user.permissions',
        subject_type='config',
    )
    return user_permissions


@router.get('/default/permissions/defaults', response_model=UserPermissions)
async def get_default_user_permissions_defaults(user=Depends(get_admin_user)):
    from weai.config.webui_chat import DEFAULT_USER_PERMISSIONS

    return {
        'workspace': WorkspacePermissions(**DEFAULT_USER_PERMISSIONS.get('workspace', {})),
        'sharing': SharingPermissions(**DEFAULT_USER_PERMISSIONS.get('sharing', {})),
        'access_grants': AccessGrantsPermissions(**DEFAULT_USER_PERMISSIONS.get('access_grants', {})),
        'chat': ChatPermissions(**DEFAULT_USER_PERMISSIONS.get('chat', {})),
        'features': FeaturesPermissions(**DEFAULT_USER_PERMISSIONS.get('features', {})),
        'settings': SettingsPermissions(**DEFAULT_USER_PERMISSIONS.get('settings', {})),
    }


# Get User Settings By Session User


@router.get('/user/settings', response_model=UserSettings | None)
async def get_user_settings_by_session_user(
    raw: bool = False,
    user=Depends(get_verified_user),
):
    # user already fetched by get_verified_user — no need to refetch
    if raw:
        return user.settings

    default_interface_settings = await Config.get('ui.default_interface_settings')
    if not isinstance(default_interface_settings, dict) or not default_interface_settings:
        return user.settings

    user_settings = user.settings.model_dump() if isinstance(user.settings, UserSettings) else dict(user.settings or {})
    ui_settings = user_settings.get('ui') if isinstance(user_settings.get('ui'), dict) else {}
    user_settings['ui'] = merge_user_ui_settings(default_interface_settings, ui_settings)

    return UserSettings.model_validate(user_settings)


# Update User Settings By Session User


@router.post('/user/settings/update', response_model=UserSettings)
async def update_user_settings_by_session_user(
    request: Request,
    form_data: UserSettings,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    updated_user_settings = form_data.model_dump(exclude_unset=True)
    ui_settings = updated_user_settings.get('ui')

    if isinstance(ui_settings, dict):
        if user.role != 'admin' and not await has_permission(
            user.id, 'settings.interface', await Config.get('user.permissions'), db=db
        ):
            # Omitted fields are unchanged, so unauthorized Interface fields can be discarded.
            for key in InterfaceSettings.model_fields:
                ui_settings.pop(key, None)

        if (
            user.role != 'admin'
            and 'system' in ui_settings
            and (
                not await has_permission(user.id, 'chat.controls', await Config.get('user.permissions'), db=db)
                or not await has_permission(user.id, 'chat.system_prompt', await Config.get('user.permissions'), db=db)
            )
        ):
            ui_settings.pop('system', None)

    if (
        user.role != 'admin'
        and ui_settings is not None
        and 'toolServers' in ui_settings
        and not await has_permission(
            user.id,
            'features.direct_tool_servers',
            await Config.get('user.permissions'),
        )
    ):
        ui_settings.pop('toolServers', None)

    ui_notifications = ui_settings.get('notifications') if isinstance(ui_settings, dict) else None
    if (
        user.role != 'admin'
        and (
            'notifications' in updated_user_settings
            or (isinstance(ui_notifications, dict) and 'webhook_url' in ui_notifications)
        )
        and not await has_permission(
            user.id,
            'features.webhooks',
            await Config.get('user.permissions'),
        )
    ):
        updated_user_settings.pop('notifications', None)
        if isinstance(ui_notifications, dict):
            ui_notifications.pop('webhook_url', None)

    user = await Users.update_user_settings_by_id(user.id, updated_user_settings, db=db)
    if user:
        await publish_event(
            request,
            EVENTS.USER_SETTINGS_UPDATED,
            actor=user,
            subject_id=user.id,
        )
        return user.settings
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )


# Get User Status By Session User


@router.get('/user/status')
async def get_user_status_by_session_user(
    request: Request,
    user=Depends(get_verified_user),
):
    if not await Config.get('users.enable_status'):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACTION_PROHIBITED,
        )
    # user already fetched by get_verified_user — no need to refetch
    return user


# Update User Status By Session User


@router.post('/user/status/update')
async def update_user_status_by_session_user(
    request: Request,
    form_data: UserStatus,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if not await Config.get('users.enable_status'):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACTION_PROHIBITED,
        )
    # user already fetched by get_verified_user — no need to refetch
    updated = await Users.update_user_status_by_id(user.id, form_data, db=db)
    if updated:
        await publish_event(
            request,
            EVENTS.USER_STATUS_UPDATED,
            actor=user,
            subject_id=user.id,
        )
        return updated
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=ERROR_MESSAGES.USER_NOT_FOUND,
    )


# Get User Info By Session User


@router.get('/user/info', response_model=dict | None)
async def get_user_info_by_session_user(user=Depends(get_verified_user)):
    # user already fetched by get_verified_user — no need to refetch
    return user.info


@router.get('/user/variables', response_model=UserVariablesResponse)
async def get_user_variables_by_session_user(user=Depends(get_verified_user)):
    return UserVariablesResponse(variables=normalize_user_variables(user.variables))


# Update User Variables By Session User


@router.post('/user/variables/update', response_model=UserVariablesResponse)
async def update_user_variables_by_session_user(
    form_data: UserVariablesForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    try:
        variables = validate_user_variables(form_data.variables)
    except ChatVariablesError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    updated = await Users.update_user_by_id(user.id, {'variables': variables}, db=db)
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )
    return UserVariablesResponse(variables=variables)


# Update User Info By Session User


@router.post('/user/info/update', response_model=dict | None)
async def update_user_info_by_session_user(  # PATCH-style merge
    form_data: dict,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Merge caller-supplied fields into the current user's info dict.

    Uses the auth-time snapshot of ``user.info`` as the merge base.  This does
    NOT eliminate lost-update races on concurrent same-user writes; real safety
    would need row locking or an optimistic-concurrency version column.
    """
    merged_info = {**(user.info or {}), **form_data}
    updated = await Users.update_user_by_id(user.id, {'info': merged_info}, db=db)
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )
    return updated.info


@router.get('/{user_id}', response_model=UserActiveResponse)
async def get_user_by_id(user_id: str, user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)):

    user = await Users.get_user_by_id(user_id, db=db)
    if user:
        groups = await Groups.get_groups_by_member_id(user_id, db=db)
        return UserActiveResponse(
            **{
                **user.model_dump(),
                'groups': [{'id': group.id, 'name': group.name} for group in groups],
                'is_active': await Users.is_user_active(user_id, db=db),
                'admin_system_prompt': user.admin_system_prompt,
            }
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )


@router.get('/{user_id}/info', response_model=UserInfoResponse)
async def get_user_info_by_id(
    user_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    user = await Users.get_user_by_id(user_id, db=db)
    if user:
        groups = await Groups.get_groups_by_member_id(user_id, db=db)
        return UserInfoResponse(
            **{
                **user.model_dump(),
                'groups': [{'id': group.id, 'name': group.name} for group in groups],
                'is_active': await Users.is_user_active(user_id, db=db),
            }
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )


@router.get('/{user_id}/oauth/sessions')
async def get_user_oauth_sessions_by_id(
    user_id: str, user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)
):
    sessions = await OAuthSessions.get_sessions_by_user_id(user_id, db=db)
    if sessions and len(sessions) > 0:
        return sessions
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )


# Get User Profile Image By Id


@router.get('/{user_id}/profile/image')
async def get_user_profile_image_by_id(user_id: str, user=Depends(get_verified_user)):
    user = await Users.get_user_by_id(user_id)
    if user:
        if user.profile_image_url:
            if user.profile_image_url.startswith('http'):
                if ENABLE_PROFILE_IMAGE_URL_FORWARDING:
                    return Response(
                        status_code=status.HTTP_302_FOUND,
                        headers={'Location': user.profile_image_url},
                    )
                # When forwarding is disabled, fall through to the
                # default image to prevent client-side IP/UA/Referer
                # leaks via 302 redirect to external origins.
            elif user.profile_image_url.startswith('data:image'):
                try:
                    header, base64_data = user.profile_image_url.split(',', 1)
                    image_data = base64.b64decode(base64_data)
                    image_buffer = io.BytesIO(image_data)
                    media_type = header.split(';')[0].lstrip('data:').lower()

                    if media_type not in PROFILE_IMAGE_ALLOWED_MIME_TYPES:
                        return FileResponse(f'{STATIC_DIR}/user.png')

                    return StreamingResponse(
                        image_buffer,
                        media_type=media_type,
                        headers={
                            'Content-Disposition': 'inline',
                            'X-Content-Type-Options': 'nosniff',
                        },
                    )
                except Exception as e:
                    pass
        return FileResponse(f'{STATIC_DIR}/user.png')
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )


# Get User Active Status By Id


@router.get('/{user_id}/active', response_model=dict)
async def get_user_active_status_by_id(
    user_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    return {
        'active': await Users.is_user_active(user_id, db=db),
    }


# Update User By Id


@router.post('/{user_id}/sessions/revoke', response_model=bool)
async def revoke_user_sessions(request: Request, user_id: str, session_user=Depends(get_admin_user)):
    target = await Users.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(404, 'User not found.')
    first_user = await Users.get_first_user()
    if first_user and first_user.id == user_id and session_user.id != user_id:
        raise HTTPException(403, detail=ERROR_MESSAGES.ACTION_PROHIBITED)
    await revoke_user_tokens(request, user_id)
    await publish_event(
        request, EVENTS.AUTH_SESSIONS_REVOKED, actor=session_user, subject_id=user_id, subject_type='user'
    )
    return True


@router.post('/{user_id}/api_key/rotate', response_model=ApiKey)
async def rotate_user_api_key_by_id(
    request: Request,
    response: Response,
    user_id: str,
    session_user: UserModel = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    target_user = await Users.get_user_by_id(user_id, db=db)
    if target_user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)

    first_user = await Users.get_first_user(db=db)
    if first_user and first_user.id == user_id and session_user.id != user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACTION_PROHIBITED)

    if not await Config.get('auth.enable_api_keys') or (
        target_user.role != 'admin'
        and not await has_permission(target_user.id, 'features.api_keys', await Config.get('user.permissions'), db=db)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.API_KEY_CREATION_NOT_ALLOWED)

    api_key = create_api_key()
    await Users.update_user_api_key_by_id(user_id, api_key, db=db)
    await publish_event(
        request,
        EVENTS.AUTH_API_KEY_CREATED,
        actor=session_user,
        subject_id=user_id,
        subject_type='user',
        source='admin',
    )
    response.headers['Cache-Control'] = 'no-store'
    return {'api_key': api_key}


@router.delete('/{user_id}/api_key', response_model=bool)
async def delete_user_api_key_by_id(
    request: Request,
    user_id: str,
    session_user: UserModel = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    target_user = await Users.get_user_by_id(user_id, db=db)
    if target_user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.USER_NOT_FOUND)

    first_user = await Users.get_first_user(db=db)
    if first_user and first_user.id == user_id and session_user.id != user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACTION_PROHIBITED)

    # Revocation must remain available when API keys or the user's permission are disabled.
    await Users.delete_user_api_key_by_id(user_id, db=db)
    await publish_event(
        request,
        EVENTS.AUTH_API_KEY_DELETED,
        actor=session_user,
        subject_id=user_id,
        subject_type='user',
        source='admin',
    )
    return True


@router.post('/{user_id}/update', response_model=AdminUserResponse | None)
async def update_user_by_id(
    request: Request,
    user_id: str,
    form_data: UserUpdateForm,
    session_user: UserModel = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    # Prevent modification of the primary admin user by other admins
    try:
        first_user = await Users.get_first_user(db=db)
        if first_user:
            if user_id == first_user.id:
                if session_user.id != user_id:
                    # If the user trying to update is the primary admin, and they are not the primary admin themselves
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=ERROR_MESSAGES.ACTION_PROHIBITED,
                    )

                if form_data.role is not None and form_data.role != 'admin':
                    # If the primary admin is trying to change their own role, prevent it
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=ERROR_MESSAGES.ACTION_PROHIBITED,
                    )

    except HTTPException:
        raise
    except Exception as e:
        log.error(f'Error checking primary admin status: {e}')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='Could not verify primary admin status.',
        )

    user = await Users.get_user_by_id(user_id, db=db)

    if user:
        if form_data.email is not None and form_data.email.lower() != user.email:
            email_user = await Users.get_user_by_email(form_data.email.lower(), db=db)
            if email_user:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.EMAIL_TAKEN,
                )

        if form_data.password:
            try:
                validate_password(form_data.password)
            except Exception as e:
                raise HTTPException(400, detail=str(e))

            hashed = await get_password_hash(form_data.password)
            if await Auths.update_user_password_by_id(user_id, hashed, db=db):
                from weai.socket.sessions import disconnect_user_sessions

                await disconnect_user_sessions(user_id)

        # Build update dict from only the provided fields
        update_data = {}
        if form_data.role is not None:
            update_data['role'] = form_data.role
        if form_data.name is not None:
            update_data['name'] = form_data.name
        if form_data.email is not None:
            update_data['email'] = form_data.email.lower()
            await Auths.update_email_by_id(user_id, form_data.email.lower(), db=db)
        if form_data.profile_image_url is not None:
            update_data['profile_image_url'] = form_data.profile_image_url
        if 'admin_system_prompt' in form_data.model_fields_set:
            raw_prompt = form_data.admin_system_prompt
            normalized_prompt = raw_prompt.strip() or None if isinstance(raw_prompt, str) else None
            if normalized_prompt != user.admin_system_prompt:
                update_data['admin_system_prompt'] = normalized_prompt

        if update_data:
            updated_user = await Users.update_user_by_id(
                user_id,
                update_data,
                db=db,
            )
        else:
            updated_user = user

        if updated_user:
            updated_fields = [field for field in update_data.keys() if field != 'role']
            role_changed = updated_user.role != user.role

            if updated_fields:
                await publish_event(
                    request,
                    EVENTS.USER_UPDATED,
                    actor=session_user,
                    subject_id=user_id,
                    data={'updated_fields': updated_fields},
                )

            if role_changed:
                await publish_event(
                    request,
                    EVENTS.USER_ROLE_UPDATED,
                    actor=session_user,
                    subject_id=user_id,
                    data={'role': updated_user.role},
                )

            if form_data.password:
                await publish_event(
                    request,
                    EVENTS.AUTH_PASSWORD_CHANGED,
                    actor=session_user,
                    subject_id=user_id,
                    subject_type='user',
                    source='admin',
                )
            return AdminUserResponse(
                **{
                    **updated_user.model_dump(),
                    'admin_system_prompt': updated_user.admin_system_prompt,
                }
            )

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(),
        )

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=ERROR_MESSAGES.USER_NOT_FOUND,
    )


# Delete User By Id


@router.delete('/{user_id}', response_model=bool)
async def delete_user_by_id(
    request: Request, user_id: str, user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)
):
    # Prevent deletion of the primary admin user
    try:
        first_user = await Users.get_first_user(db=db)
        if first_user and user_id == first_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=ERROR_MESSAGES.ACTION_PROHIBITED,
            )
    except HTTPException:
        raise
    except Exception as e:
        log.error(f'Error checking primary admin status: {e}')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='Could not verify primary admin status.',
        )

    if user.id != user_id:
        result = await Auths.delete_auth_by_id(user_id, db=db)

        if result:
            await publish_event(
                request,
                EVENTS.USER_DELETED,
                actor=user,
                subject_id=user_id,
            )
            return True

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DELETE_USER_ERROR,
        )

    # Prevent self-deletion
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=ERROR_MESSAGES.ACTION_PROHIBITED,
    )


# Get User Groups By Id


@router.get('/{user_id}/groups')
async def get_user_groups_by_id(
    user_id: str,
    include_inherited: bool = False,
    user=Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await user_groups_response(user_id, include_inherited, db)


# Get User Preview


@router.get('/{user_id}/preview')
async def get_user_preview(
    user_id: str,
    user=Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Show what resources a specific user can access across all their groups."""
    target_user = await Users.get_user_by_id(user_id, db=db)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.USER_NOT_FOUND,
        )

    # Get all group IDs this user belongs to
    user_groups = await Groups.get_groups_by_member_id(user_id, db=db, include_inherited=True)
    user_group_ids = {g.id for g in user_groups}

    all_models = await Models.get_all_models(db=db)
    active_models = [m for m in all_models if m.is_active]
    owned_model_ids = {m.id for m in active_models if m.user_id == user_id}
    granted_model_ids = await AccessGrants.get_accessible_resource_ids(
        user_id=user_id,
        resource_type='model',
        resource_ids=[m.id for m in active_models if m.user_id != user_id],
        permission='read',
        user_group_ids=user_group_ids,
        db=db,
    )
    accessible_model_ids = owned_model_ids | granted_model_ids

    all_knowledge = await Knowledges.get_knowledge_bases(db=db)
    owned_knowledge_ids = {k.id for k in all_knowledge if k.user_id == user_id}
    granted_knowledge_ids = await AccessGrants.get_accessible_resource_ids(
        user_id=user_id,
        resource_type='knowledge',
        resource_ids=[k.id for k in all_knowledge if k.user_id != user_id],
        permission='read',
        user_group_ids=user_group_ids,
        db=db,
    )
    accessible_knowledge_ids = owned_knowledge_ids | granted_knowledge_ids

    all_tools = await Tools.get_tools(defer_content=True, db=db)
    owned_tool_ids = {t.id for t in all_tools if t.user_id == user_id}
    granted_tool_ids = await AccessGrants.get_accessible_resource_ids(
        user_id=user_id,
        resource_type='tool',
        resource_ids=[t.id for t in all_tools if t.user_id != user_id],
        permission='read',
        user_group_ids=user_group_ids,
        db=db,
    )
    accessible_tool_ids = owned_tool_ids | granted_tool_ids

    return {
        'user': {'id': target_user.id, 'name': target_user.name},
        'groups': [{'id': g.id, 'name': g.name} for g in user_groups],
        'models': {
            'items': [{'id': m.id, 'name': m.name} for m in active_models if m.id in accessible_model_ids],
            'total': len(active_models),
        },
        'knowledge': {
            'items': [{'id': k.id, 'name': k.name} for k in all_knowledge if k.id in accessible_knowledge_ids],
            'total': len(all_knowledge),
        },
        'tools': {
            'items': [{'id': t.id, 'name': t.name} for t in all_tools if t.id in accessible_tool_ids],
            'total': len(all_tools),
        },
    }


async def user_groups_response(user_id, include_inherited, db):
    direct = await Groups.get_groups_by_member_id(user_id, db=db)
    if not include_inherited:
        return direct
    direct_ids = {g.id for g in direct}
    effective = await Groups.get_groups_by_member_id(user_id, db=db, include_inherited=True)
    return [{**g.model_dump(), 'membership_type': 'direct' if g.id in direct_ids else 'inherited'} for g in effective]
