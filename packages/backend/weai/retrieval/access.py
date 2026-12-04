from __future__ import annotations

import logging
import re

from weai.env import ENABLE_RETRIEVAL_UNSCOPED_COLLECTIONS
from weai.models.knowledge import Knowledges
from weai.models.users import UserModel
from weai.utils.access_control.files import has_access_to_file

log = logging.getLogger(__name__)

# UUIDs, SHA-256 digests, and prefixed variants thereof all fit [A-Za-z0-9_-].
# Anything else cannot be a real WeAI collection and could break out of
# a Milvus expression literal.
_SAFE_COLLECTION_NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,255}$')


def _is_safe_collection_name(name: str) -> bool:
    return isinstance(name, str) and bool(_SAFE_COLLECTION_NAME_RE.match(name))


def resolve_collection_names(collection_name: str) -> set[str]:
    """Names that may share a vector collection after backend normalization."""
    normalized_name = collection_name.lower().replace('_', '-').strip('-')
    collection_names = {normalized_name}
    # Weaviate prepends C to digit-leading names, so both spellings can reach the same collection.
    if normalized_name[:1].isdigit():
        collection_names.add(f'c{normalized_name}')
    elif normalized_name.startswith('c') and normalized_name[1:2].isdigit():
        collection_names.add(normalized_name[1:])
    return collection_names


async def has_access_to_collection(collection_name: str, user: UserModel, access_type: str) -> bool:
    """Require access to every recognized collection, preserving the policy for unknown names."""
    has_authorized_collection = False
    for resolved_name in resolve_collection_names(collection_name):
        if resolved_name == 'knowledge-bases':
            return False
        if resolved_name.startswith('file-'):
            has_access = await has_access_to_file(
                file_id=resolved_name[len('file-') :], access_type=access_type, user=user
            )
        elif resolved_name.startswith('user-memory-'):
            has_access = resolved_name == f'user-memory-{user.id}'
        elif resolved_name.startswith('web-search-'):
            has_access = resolved_name.startswith(f'web-search-{user.id}-')
        else:
            has_access = await Knowledges.check_access_by_user_id(resolved_name, user.id, permission=access_type)
            if not has_access and not await Knowledges.get_knowledge_by_id(resolved_name):
                continue

        # A denied collection must win even when another name is authorized or unscoped names are enabled.
        if not has_access:
            return False
        has_authorized_collection = True

    return has_authorized_collection or ENABLE_RETRIEVAL_UNSCOPED_COLLECTIONS


async def filter_accessible_collections(
    collection_names: set[str],
    user: UserModel,
    access_type: str = 'read',
) -> set[str]:
    """Return only the collection names the user is allowed to access.

    Admins bypass all checks. For non-admins the policy is:
      - any name with characters outside [A-Za-z0-9_-] -> rejected
      - file-*          -> validated via has_access_to_file
      - user-memory-*   -> must match user's own memory collection
      - web-search-*    -> ephemeral per-query collections, owner-bound to web-search-{user.id}-*
      - knowledge-bases -> always denied (system meta-collection)
      - everything else -> if the name matches a knowledge base, validated via
                           Knowledges.check_access_by_user_id; if no such KB exists, denied
                           by default unless ENABLE_RETRIEVAL_UNSCOPED_COLLECTIONS is True.
    """
    # Applied before the admin bypass — malformed names should never reach the vector store.
    safe_names = {n for n in collection_names if _is_safe_collection_name(n)}
    rejected = collection_names - safe_names
    if rejected:
        log.warning(
            'filter_accessible_collections: rejected %d collection name(s) with unsafe characters (user_id=%s)',
            len(rejected),
            getattr(user, 'id', '<unknown>'),
        )

    if user.role == 'admin':
        return safe_names

    validated = set()
    for collection_name in safe_names:
        if await has_access_to_collection(collection_name, user, access_type):
            validated.add(collection_name)
    return validated
