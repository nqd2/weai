from __future__ import annotations

import asyncio
import base64
import fnmatch
import logging
import re
from types import SimpleNamespace

import aiohttp
from fastapi import HTTPException, status

from weai.config import (
    DEFAULT_USER_ROLE,
    ENABLE_OAUTH,
    ENABLE_OAUTH_GROUP_CREATION,
    ENABLE_OAUTH_GROUP_MANAGEMENT,
    ENABLE_OAUTH_ROLE_MANAGEMENT,
    ENABLE_OAUTH_SIGNUP,
    JWT_EXPIRES_IN,
    OAUTH_ACCESS_TOKEN_REQUEST_INCLUDE_CLIENT_ID,
    OAUTH_ADMIN_ROLES,
    OAUTH_ALLOWED_DOMAINS,
    OAUTH_ALLOWED_ROLES,
    OAUTH_AUDIENCE,
    OAUTH_AUTHORIZE_PARAMS,
    OAUTH_BLOCKED_GROUPS,
    OAUTH_CLIENT_TIMEOUT,
    OAUTH_EMAIL_CLAIM,
    OAUTH_GROUP_DEFAULT_SHARE,
    OAUTH_GROUPS_CLAIM,
    OAUTH_GROUPS_SEPARATOR,
    OAUTH_MERGE_ACCOUNTS_BY_EMAIL,
    OAUTH_PICTURE_CLAIM,
    OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE,
    OAUTH_ROLES_CLAIM,
    OAUTH_ROLES_SEPARATOR,
    OAUTH_SUB_CLAIM,
    OAUTH_UPDATE_EMAIL_ON_LOGIN,
    OAUTH_UPDATE_NAME_ON_LOGIN,
    OAUTH_UPDATE_PICTURE_ON_LOGIN,
    OAUTH_USERNAME_CLAIM,
    WEBHOOK_URL,
)
from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_ALLOW_REDIRECTS, AIOHTTP_CLIENT_SESSION_SSL
from weai.events import EVENTS, publish_event
from weai.models.config import Config
from weai.models.groups import GroupForm, GroupModel, Groups, GroupUpdateForm
from weai.models.users import Users
from weai.retrieval.web.utils import assert_identity_encoding, get_ssrf_safe_session, validate_url
from weai.utils.json_codec import JSONCodec
from weai.utils.validate import validate_image_url

log = logging.getLogger(__name__)


OAUTH_RUNTIME_CONFIG = {
    'DEFAULT_USER_ROLE': ('ui.default_user_role', DEFAULT_USER_ROLE),
    'ENABLE_OAUTH': ('oauth.enable', ENABLE_OAUTH),
    'ENABLE_OAUTH_SIGNUP': ('oauth.enable_signup', ENABLE_OAUTH_SIGNUP),
    'OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE': (
        'oauth.refresh_token.include_scope',
        OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE,
    ),
    'OAUTH_MERGE_ACCOUNTS_BY_EMAIL': (
        'oauth.merge_accounts_by_email',
        OAUTH_MERGE_ACCOUNTS_BY_EMAIL,
    ),
    'ENABLE_OAUTH_ROLE_MANAGEMENT': (
        'oauth.enable_role_mapping',
        ENABLE_OAUTH_ROLE_MANAGEMENT,
    ),
    'ENABLE_OAUTH_GROUP_MANAGEMENT': (
        'oauth.enable_group_mapping',
        ENABLE_OAUTH_GROUP_MANAGEMENT,
    ),
    'ENABLE_OAUTH_GROUP_CREATION': (
        'oauth.enable_group_creation',
        ENABLE_OAUTH_GROUP_CREATION,
    ),
    'OAUTH_GROUP_DEFAULT_SHARE': (
        'oauth.group_default_share',
        OAUTH_GROUP_DEFAULT_SHARE,
    ),
    'OAUTH_BLOCKED_GROUPS': ('oauth.blocked_groups', OAUTH_BLOCKED_GROUPS),
    'OAUTH_ROLES_CLAIM': ('oauth.roles_claim', OAUTH_ROLES_CLAIM),
    'OAUTH_SUB_CLAIM': ('oauth.sub_claim', OAUTH_SUB_CLAIM),
    'OAUTH_GROUPS_CLAIM': ('oauth.group_claim', OAUTH_GROUPS_CLAIM),
    'OAUTH_EMAIL_CLAIM': ('oauth.email_claim', OAUTH_EMAIL_CLAIM),
    'OAUTH_PICTURE_CLAIM': ('oauth.picture_claim', OAUTH_PICTURE_CLAIM),
    'OAUTH_USERNAME_CLAIM': ('oauth.username_claim', OAUTH_USERNAME_CLAIM),
    'OAUTH_ALLOWED_ROLES': ('oauth.allowed_roles', OAUTH_ALLOWED_ROLES),
    'OAUTH_ADMIN_ROLES': ('oauth.admin_roles', OAUTH_ADMIN_ROLES),
    'OAUTH_ALLOWED_DOMAINS': ('oauth.allowed_domains', OAUTH_ALLOWED_DOMAINS),
    'WEBHOOK_URL': ('webhook_url', WEBHOOK_URL),
    'JWT_EXPIRES_IN': ('auth.jwt_expiry', JWT_EXPIRES_IN),
    'OAUTH_UPDATE_PICTURE_ON_LOGIN': (
        'oauth.update_picture_on_login',
        OAUTH_UPDATE_PICTURE_ON_LOGIN,
    ),
    'OAUTH_UPDATE_NAME_ON_LOGIN': (
        'oauth.update_name_on_login',
        OAUTH_UPDATE_NAME_ON_LOGIN,
    ),
    'OAUTH_UPDATE_EMAIL_ON_LOGIN': (
        'oauth.update_email_on_login',
        OAUTH_UPDATE_EMAIL_ON_LOGIN,
    ),
    'OAUTH_AUDIENCE': ('oauth.audience', OAUTH_AUDIENCE),
}


def _default_value(value):
    return getattr(value, 'value', value)


def _get_claim(claims: dict, claim: str) -> list | str | int | None:
    """Read nested or flat claims, preserving explicit empty values and zero."""
    value = claims
    for key in claim.split('.'):
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, (list, str, int)):
        value = claims.get(claim)
    return value if isinstance(value, (list, str, int)) else None


async def get_oauth_runtime_config() -> SimpleNamespace:
    keys = [key for key, _default in OAUTH_RUNTIME_CONFIG.values()]
    stored = await Config.get_many(*keys)
    values = {name: stored.get(key, _default_value(default)) for name, (key, default) in OAUTH_RUNTIME_CONFIG.items()}
    return SimpleNamespace(**values)


def is_in_blocked_groups(group_name: str, groups: list) -> bool:
    """
    Check if a group name matches any blocked pattern.
    Supports exact matches, shell-style wildcards (*, ?), and regex patterns.

    Args:
        group_name: The group name to check
        groups: List of patterns to match against

    Returns:
        True if the group is blocked, False otherwise
    """
    if not groups:
        return False

    for group_pattern in groups:
        if not group_pattern:  # Skip empty patterns
            continue

        # Exact match
        if group_name == group_pattern:
            return True

        # Try as regex pattern first if it contains regex-specific characters
        if any(char in group_pattern for char in ['^', '$', '[', ']', '(', ')', '{', '}', '+', '\\', '|']):
            try:
                # Use the original pattern as-is for regex matching
                if re.search(group_pattern, group_name):
                    return True
            except re.error:
                # If regex is invalid, fall through to wildcard check
                pass

        # Shell-style wildcard match (supports * and ?)
        if '*' in group_pattern or '?' in group_pattern:
            if fnmatch.fnmatch(group_name, group_pattern):
                return True

    return False


def _parse_blocked_groups(value) -> list[str]:
    """Accept JSON arrays, persisted lists, and comma-separated admin input."""
    if isinstance(value, str):
        try:
            parsed = JSONCodec.loads(value)
        except JSONCodec.JSONDecodeError:
            parsed = None
        value = parsed if isinstance(parsed, list) else [group.strip() for group in value.split(',')]
    if not isinstance(value, list):
        return []
    return [group for group in value if isinstance(group, str) and group]


class OAuthSSOProvisioningMixin:
    """Role, group, and profile provisioning helpers for SSO OAuth logins."""

    async def get_user_role(self, user, user_data, *, token_claims: dict | None = None):
        auth_config = await get_oauth_runtime_config()
        user_count = await Users.get_num_users()
        if user and user_count == 1:
            # If the user is the only user, assign the role "admin" - actually repairs role for single user on login
            log.debug('Assigning the only user the admin role')
            return 'admin'
        if not user and user_count == 0:
            # First-user bootstrap: skip role management gating so the
            # instance can be initialized.  We intentionally return the
            # default role here (not 'admin') — admin promotion happens
            # race-safely *after* insert via get_num_users() == 1.
            log.debug('First user bootstrap: using default role (admin promotion deferred to post-insert)')
            return auth_config.DEFAULT_USER_ROLE

        if auth_config.ENABLE_OAUTH_ROLE_MANAGEMENT:
            log.debug('Running OAUTH Role management')
            oauth_claim = auth_config.OAUTH_ROLES_CLAIM
            oauth_allowed_roles = auth_config.OAUTH_ALLOWED_ROLES
            oauth_admin_roles = auth_config.OAUTH_ADMIN_ROLES
            oauth_roles = []
            # Keep existing users at their current role unless the provider sent roles.
            role = user.role if user else auth_config.DEFAULT_USER_ROLE

            if oauth_claim:
                claim_data = _get_claim(user_data, oauth_claim)
                if claim_data is None and token_claims is not None:
                    claim_data = _get_claim(token_claims, oauth_claim)

                if isinstance(claim_data, list):
                    oauth_roles = claim_data
                elif isinstance(claim_data, str):
                    # Split by the configured separator if present
                    if OAUTH_ROLES_SEPARATOR and OAUTH_ROLES_SEPARATOR in claim_data:
                        oauth_roles = claim_data.split(OAUTH_ROLES_SEPARATOR)
                    else:
                        oauth_roles = [claim_data]
                elif isinstance(claim_data, int):
                    oauth_roles = [str(claim_data)]

            if token_claims is not None and not oauth_roles and oauth_allowed_roles and '*' not in oauth_allowed_roles:
                log.warning('Token exchange denied: no readable roles claim in userinfo or the token')
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

            log.debug('Oauth Roles claim: %s', oauth_claim)
            log.debug('User roles from oauth: %s', oauth_roles)
            log.debug('Accepted user roles: %s', oauth_allowed_roles)
            log.debug('Accepted admin roles: %s', oauth_admin_roles)

            # If roles are present in the token, they must match; otherwise deny access
            if oauth_roles:
                matched = False
                for allowed_role in oauth_allowed_roles:
                    if allowed_role == '*' or allowed_role in oauth_roles:
                        log.debug('Assigned user the user role')
                        role = 'user'
                        matched = True
                        break
                for admin_role in oauth_admin_roles:
                    if admin_role in oauth_roles:
                        log.debug('Assigned user the admin role')
                        role = 'admin'
                        matched = True
                        break
                if not matched:
                    log.warning(
                        f'OAuth role management enabled but user roles do not match any allowed/admin roles. '
                        f'User roles: {oauth_roles}, allowed: {oauth_allowed_roles}, admin: {oauth_admin_roles}'
                    )
                    raise HTTPException(
                        status.HTTP_403_FORBIDDEN,
                        detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                    )
        else:
            if not user:
                # If role management is disabled, use the default role for new users
                role = auth_config.DEFAULT_USER_ROLE
            else:
                # If role management is disabled, use the existing role for existing users
                role = user.role

        return role

    async def update_user_role_from_oauth(
        self,
        request,
        user,
        user_data,
        provider,
        *,
        token_claims: dict | None = None,
        db=None,
    ):
        determined_role = await self.get_user_role(user, user_data, token_claims=token_claims)
        if user.role == determined_role:
            return user

        updated_user = await Users.update_user_role_by_id(user.id, determined_role, db=db)
        user = updated_user or user
        user.role = determined_role
        await publish_event(
            request,
            EVENTS.USER_ROLE_UPDATED,
            actor=user,
            subject_id=user.id,
            source='oauth',
            data={'role': determined_role, 'provider': provider},
        )

        return user

    async def update_user_groups(
        self, request, user, user_data, default_permissions, db=None, *, token_claims: dict | None = None
    ):
        auth_config = await get_oauth_runtime_config()
        log.debug('Running OAUTH Group management')
        oauth_claim = auth_config.OAUTH_GROUPS_CLAIM

        blocked_groups = _parse_blocked_groups(auth_config.OAUTH_BLOCKED_GROUPS)

        user_oauth_groups = []
        if oauth_claim:
            claim_data = _get_claim(user_data, oauth_claim)
            if claim_data is None and token_claims is not None:
                claim_data = _get_claim(token_claims, oauth_claim)

            if isinstance(claim_data, list):
                user_oauth_groups = claim_data
            elif isinstance(claim_data, str):
                # Split by the configured separator if present
                if OAUTH_GROUPS_SEPARATOR in claim_data:
                    user_oauth_groups = claim_data.split(OAUTH_GROUPS_SEPARATOR)
                else:
                    user_oauth_groups = [claim_data]
            else:
                user_oauth_groups = []

        user_current_groups: list[GroupModel] = await Groups.get_groups_by_member_id(user.id, db=db)
        all_available_groups: list[GroupModel] = await Groups.get_all_groups(db=db)

        # Create groups if they don't exist and creation is enabled
        if auth_config.ENABLE_OAUTH_GROUP_CREATION:
            log.debug('Checking for missing groups to create...')
            all_group_names = {g.name for g in all_available_groups}
            groups_created = False
            # Determine creator ID: Prefer admin, fallback to current user if no admin exists
            admin_user = await Users.get_super_admin_user()
            creator_id = admin_user.id if admin_user else user.id
            log.debug('Using creator ID %s for potential group creation.', creator_id)

            for group_name in user_oauth_groups:
                if group_name not in all_group_names and not is_in_blocked_groups(group_name, blocked_groups):
                    log.info("Group '%s' not found via OAuth claim. Creating group...", group_name)
                    try:
                        new_group_form = GroupForm(
                            name=group_name,
                            description=f"Group '{group_name}' created automatically via OAuth.",
                            permissions=default_permissions,  # Use default permissions from function args
                            data={'config': {'share': auth_config.OAUTH_GROUP_DEFAULT_SHARE}},
                        )
                        # Use determined creator ID (admin or fallback to current user)
                        created_group = await Groups.insert_new_group(creator_id, new_group_form, db=db)
                        if created_group:
                            log.info(
                                "Successfully created group '%s' with ID %s using creator ID %s",
                                group_name,
                                created_group.id,
                                creator_id,
                            )
                            groups_created = True
                            # Add to local set to prevent duplicate creation attempts in this run
                            all_group_names.add(group_name)
                            await publish_event(
                                request,
                                EVENTS.GROUP_CREATED,
                                subject_id=created_group.id,
                                source='oauth',
                                data={'name': created_group.name},
                            )
                        else:
                            log.error(f"Failed to create group '{group_name}' via OAuth.")
                    except Exception as e:
                        log.error(f"Error creating group '{group_name}' via OAuth: {e}")

            # Refresh the list of all available groups if any were created
            if groups_created:
                all_available_groups = await Groups.get_all_groups(db=db)
                log.debug('Refreshed list of all available groups after creation.')

        log.debug('Oauth Groups claim: %s', oauth_claim)
        log.debug('User oauth groups: %s', user_oauth_groups)
        log.debug("User's current groups: %s", [g.name for g in user_current_groups])
        log.debug('All groups available in WeAI: %s', [g.name for g in all_available_groups])

        # Remove groups that user is no longer a part of
        for group_model in user_current_groups:
            if (
                user_oauth_groups
                and group_model.name not in user_oauth_groups
                and not is_in_blocked_groups(group_model.name, blocked_groups)
            ):
                # Remove group from user
                log.debug('Removing user from group %s as it is no longer in their oauth groups', group_model.name)
                if await Groups.remove_users_from_group(group_model.id, [user.id], db=db):
                    await publish_event(
                        request,
                        EVENTS.GROUP_MEMBER_REMOVED,
                        actor=user,
                        subject_id=group_model.id,
                        source='oauth',
                        data={'user_ids': [user.id]},
                    )

                # In case a group is created, but perms are never assigned to the group by hitting "save"
                group_permissions = group_model.permissions
                if not group_permissions:
                    group_permissions = default_permissions

                await Groups.update_group_by_id(
                    id=group_model.id,
                    form_data=GroupUpdateForm(
                        name=group_model.name,
                        description=group_model.description,
                        permissions=group_permissions,
                    ),
                    overwrite=False,
                    db=db,
                )

        # Add user to new groups
        for group_model in all_available_groups:
            if (
                user_oauth_groups
                and group_model.name in user_oauth_groups
                and not any(gm.name == group_model.name for gm in user_current_groups)
                and not is_in_blocked_groups(group_model.name, blocked_groups)
            ):
                # Add user to group
                log.debug('Adding user to group %s as it was found in their oauth groups', group_model.name)

                if await Groups.add_users_to_group(group_model.id, [user.id], db=db):
                    await publish_event(
                        request,
                        EVENTS.GROUP_MEMBER_ADDED,
                        actor=user,
                        subject_id=group_model.id,
                        source='oauth',
                        data={'user_ids': [user.id]},
                    )

                # In case a group is created, but perms are never assigned to the group by hitting "save"
                group_permissions = group_model.permissions
                if not group_permissions:
                    group_permissions = default_permissions

                await Groups.update_group_by_id(
                    id=group_model.id,
                    form_data=GroupUpdateForm(
                        name=group_model.name,
                        description=group_model.description,
                        permissions=group_permissions,
                    ),
                    overwrite=False,
                    db=db,
                )

    async def _process_picture_url(self, picture_url: str, access_token: str = None) -> str:
        """Process a picture URL and return a base64 encoded data URL.

        Args:
            picture_url: The URL of the picture to process
            access_token: Optional OAuth access token for authenticated requests

        Returns:
            A data URL containing the base64 encoded picture, or "/user.png" if processing fails
        """
        if not picture_url:
            return '/user.png'

        try:
            await asyncio.to_thread(validate_url, picture_url)

            headers = {'Accept-Encoding': 'identity'}
            if access_token:
                headers['Authorization'] = f'Bearer {access_token}'
            # get_ssrf_safe_session pins the connect-time IP (defeats DNS rebinding); allow_redirects=False keeps validate_url's vet authoritative.
            async with get_ssrf_safe_session() as session:
                async with session.get(
                    picture_url,
                    headers=headers,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    allow_redirects=AIOHTTP_CLIENT_ALLOW_REDIRECTS,
                ) as resp:
                    if resp.ok:
                        assert_identity_encoding(resp.headers.getall('Content-Encoding', ()))
                        upstream_mime = (resp.headers.get('Content-Type', '') or '').split(';', 1)[0].strip().lower()
                        picture = await resp.read()
                        base64_encoded_picture = base64.b64encode(picture).decode('utf-8')
                        try:
                            return validate_image_url(f'data:{upstream_mime};base64,{base64_encoded_picture}')
                        except ValueError:
                            log.warning(
                                f'Rejected OAuth profile picture from {picture_url}: '
                                f'MIME {upstream_mime!r} is not allowed'
                            )
                            return '/user.png'
                    else:
                        log.warning(f'Failed to fetch profile picture from {picture_url}')
                        return '/user.png'
        except Exception as e:
            log.error(f"Error processing profile picture '{picture_url}': {e}")
            return '/user.png'
