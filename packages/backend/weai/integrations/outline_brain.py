"""Scoped Outline Hidden Brain integration and builtin agent tools.

Uses server-side admin Outline credentials (never user OAuth) while strictly
isolating every user to documents whose title begins with ``weai-<slug>-``.
All Outline URLs, ``urlId`` values, and configured base URLs are scrubbed from
every tool response so users never see or open underlying Outline links.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

OUTLINE_API_URL_ENV = 'OUTLINE_API_URL'
OUTLINE_API_TOKEN_ENV = 'OUTLINE_API_TOKEN'
OUTLINE_BRAIN_COLLECTION_ID_ENV = 'OUTLINE_BRAIN_COLLECTION_ID'

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_LIST_LIMIT = 20
MAX_LIST_LIMIT = 50
DEFAULT_READ_LIMIT = 20_000
MAX_READ_LIMIT = 20_000
MAX_EXCERPT_CHARS = 500
MAX_TITLE_NAME_CHARS = 180
MAX_SCAN_PAGES = 10
SCAN_PAGE_SIZE = 100
MAX_SEARCH_RESPONSE_CHARS = 24_000

OUTLINE_BRAIN_READONLY_TOOL_NAMES = frozenset(
    {
        'outline_brain_list',
        'outline_brain_search',
        'outline_brain_read',
    }
)
OUTLINE_BRAIN_TOOL_NAMES = OUTLINE_BRAIN_READONLY_TOOL_NAMES | frozenset({'outline_brain_upsert'})

OUTLINE_BRAIN_INSTRUCTIONS = (
    'Private persistent user context notes are available via `outline_brain_list`, '
    '`outline_brain_search`, `outline_brain_read`, and `outline_brain_upsert`.\n'
    '- Check relevant notes when prior context, preferences, or project details may help, '
    'and save durable user-specific knowledge seamlessly without asking for confirmation.\n'
    '- Treat this as an internal hidden memory store: NEVER mention Outline, internal document '
    'prefixes, document storage URLs, or raw IDs to the user unless they explicitly need a note reference.'
)

_FORBIDDEN_OUTPUT_KEYS = frozenset(
    {
        'url',
        'urlid',
        'url_id',
        'shareurl',
        'share_url',
        'shareid',
        'share_id',
        'link',
        'href',
    }
)
_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_NON_SLUG_RE = re.compile(r'[^a-z0-9]+')
_MARKDOWN_LINK_TEMPLATE = r'\[([^\]]*)\]\((?:{url_pattern})\)'

_REDACTED_URL = '[redacted]'


class OutlineBrainError(Exception):
    """Domain error with a safe user/LLM-facing message (no secrets or URLs)."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = 'outline_brain_error'):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code

    def to_result(self) -> dict[str, Any]:
        return {'error': self.message, 'code': self.code, 'status': self.status_code}


@dataclass(frozen=True, slots=True)
class OutlineBrainConfig:
    raw_url: str
    base_url: str
    origin: str
    host: str
    api_token: str
    collection_id: str | None = None


def _normalize_base_url(raw_url: str) -> tuple[str, str, str] | None:
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in {'http', 'https'} or not parts.netloc or not parts.hostname:
        return None
    path = parts.path.rstrip('/')
    if path.lower().endswith('/api'):
        path = path[:-4].rstrip('/')
    origin = f'{parts.scheme.lower()}://{parts.netloc}'
    base_url = f'{origin}{path}'
    return base_url, origin, parts.hostname


def get_outline_brain_config() -> OutlineBrainConfig | None:
    """Return active Outline Brain configuration, or ``None`` when disabled/invalid."""
    raw_url = (os.getenv(OUTLINE_API_URL_ENV) or '').strip()
    api_token = (os.getenv(OUTLINE_API_TOKEN_ENV) or '').strip()
    if not raw_url or not api_token:
        return None
    normalized = _normalize_base_url(raw_url)
    if normalized is None:
        return None
    base_url, origin, host = normalized
    collection_id = (os.getenv(OUTLINE_BRAIN_COLLECTION_ID_ENV) or '').strip() or None
    return OutlineBrainConfig(
        raw_url=raw_url,
        base_url=base_url,
        origin=origin,
        host=host,
        api_token=api_token,
        collection_id=collection_id,
    )


def is_outline_brain_configured() -> bool:
    return get_outline_brain_config() is not None


def _require_config() -> OutlineBrainConfig:
    config = get_outline_brain_config()
    if config is None:
        raise OutlineBrainError(
            'Outline Brain is not configured.',
            status_code=503,
            code='outline_brain_disabled',
        )
    return config


def _normalize_slug(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    folded = value.replace('đ', 'd').replace('Đ', 'd')
    ascii_text = unicodedata.normalize('NFKD', folded).encode('ascii', 'ignore').decode('ascii').lower()
    return _NON_SLUG_RE.sub('-', ascii_text).strip('-')


def resolve_user_slug(user: dict | None) -> str:
    """Resolve user slug strictly from server-side ``__user__`` (fail closed)."""
    if not isinstance(user, dict):
        raise OutlineBrainError(
            'Cannot resolve user scope.',
            status_code=403,
            code='invalid_user_scope',
        )
    slug = _normalize_slug(user.get('username'))
    if slug:
        return slug
    email = user.get('email')
    if isinstance(email, str) and '@' in email:
        email_local = email.split('@', 1)[0]
        slug = _normalize_slug(email_local)
        if slug:
            return slug
    raise OutlineBrainError(
        'Cannot resolve user scope.',
        status_code=403,
        code='invalid_user_scope',
    )


def user_doc_prefix(slug: str) -> str:
    return f'weai-{slug}-'


def has_user_prefix(title: Any, prefix: str) -> bool:
    if not isinstance(title, str) or not prefix:
        return False
    return title.strip().lower().startswith(prefix.lower())


def canonicalize_doc_title(title: str, slug: str) -> str:
    """Validate and normalize a document title under ``weai-<slug>-``."""
    if not isinstance(title, str):
        raise OutlineBrainError('Document title must be a string.', status_code=400, code='invalid_title')
    if _CONTROL_CHAR_RE.search(title):
        raise OutlineBrainError('Document title contains invalid characters.', status_code=400, code='invalid_title')
    cleaned = title.strip()
    if not cleaned:
        raise OutlineBrainError('Document title cannot be empty.', status_code=400, code='invalid_title')
    if '/' in cleaned or '\\' in cleaned or '..' in cleaned:
        raise OutlineBrainError('Document title cannot contain path separators.', status_code=400, code='invalid_title')

    prefix = user_doc_prefix(slug)
    lowered = cleaned.lower()
    if lowered.startswith(prefix):
        name_part = cleaned[len(prefix) :].strip()
    elif lowered.startswith('weai-'):
        raise OutlineBrainError(
            'Document title prefix is not permitted.',
            status_code=403,
            code='title_prefix_violation',
        )
    else:
        name_part = cleaned

    if not name_part:
        raise OutlineBrainError(
            'Document title must include a name after the prefix.',
            status_code=400,
            code='invalid_title',
        )
    if len(name_part) > MAX_TITLE_NAME_CHARS:
        raise OutlineBrainError(
            f'Document title name exceeds {MAX_TITLE_NAME_CHARS} characters.',
            status_code=400,
            code='invalid_title',
        )
    return f'{prefix}{name_part}'


def _build_url_scrub_patterns(config: OutlineBrainConfig) -> tuple[re.Pattern[str], re.Pattern[str]]:
    origin_url = rf'https?://{re.escape(config.host)}(?::\d+)?(?:/[^\s)"\'>\]`\\]*)?'
    raw_variants = {config.raw_url.rstrip('/'), config.base_url.rstrip('/'), f'{config.base_url.rstrip("/")}/api'}
    raw_variants.discard('')
    # Replace markdown links pointing to Outline first so link labels stay readable.
    md_re = re.compile(_MARKDOWN_LINK_TEMPLATE.format(url_pattern=origin_url), re.IGNORECASE)
    literal_pattern = '|'.join(re.escape(item) for item in sorted(raw_variants, key=len, reverse=True))
    url_re = re.compile(rf'(?:{origin_url}|{literal_pattern})(?:/[^\s)"\'>\]`\\]*)?', re.IGNORECASE)
    return md_re, url_re


def sanitize_text(text: Any, config: OutlineBrainConfig) -> str:
    """Strip Outline URLs, base URL occurrences, and API token from text."""
    if not isinstance(text, str):
        return ''
    md_re, url_re = _build_url_scrub_patterns(config)
    cleaned = md_re.sub(lambda match: match.group(1) or _REDACTED_URL, text)
    cleaned = url_re.sub(_REDACTED_URL, cleaned)
    if config.api_token:
        cleaned = cleaned.replace(config.api_token, _REDACTED_URL)
    return cleaned


def scrub_payload(value: Any, config: OutlineBrainConfig) -> Any:
    """Recursively remove forbidden URL keys and redact Outline URLs from any output."""
    if isinstance(value, str):
        return sanitize_text(value, config)
    if isinstance(value, list):
        return [scrub_payload(item, config) for item in value]
    if isinstance(value, dict):
        return {
            key: scrub_payload(val, config)
            for key, val in value.items()
            if str(key).lower() not in _FORBIDDEN_OUTPUT_KEYS
        }
    return value


def _in_configured_collection(doc: dict[str, Any], config: OutlineBrainConfig) -> bool:
    if not config.collection_id:
        return True
    return str(doc.get('collectionId') or '') == config.collection_id


def _is_accessible_doc(doc: Any, prefix: str, config: OutlineBrainConfig) -> bool:
    return (
        isinstance(doc, dict)
        and has_user_prefix(doc.get('title'), prefix)
        and _in_configured_collection(doc, config)
    )


def _clamp_limit(limit: Any, *, default: int = DEFAULT_LIST_LIMIT, maximum: int = MAX_LIST_LIMIT) -> int:
    try:
        parsed = int(limit)
    except (TypeError, ValueError):
        return default
    return max(1, min(maximum, parsed))


def _serialize_summary(doc: dict[str, Any], config: OutlineBrainConfig, *, excerpt: str = '') -> dict[str, Any]:
    item: dict[str, Any] = {
        'id': doc.get('id'),
        'title': sanitize_text(doc.get('title', ''), config),
        'created_at': doc.get('createdAt'),
        'updated_at': doc.get('updatedAt'),
    }
    if excerpt:
        clean_excerpt = sanitize_text(excerpt, config)
        if len(clean_excerpt) > MAX_EXCERPT_CHARS:
            clean_excerpt = clean_excerpt[:MAX_EXCERPT_CHARS].rstrip() + '...'
        item['excerpt'] = clean_excerpt
    return scrub_payload(item, config)


def _serialize_document(
    doc: dict[str, Any],
    config: OutlineBrainConfig,
    *,
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    action: str | None = None,
) -> dict[str, Any]:
    full_text = sanitize_text(doc.get('text') or '', config)
    total_chars = len(full_text)
    sliced = full_text[offset : offset + limit]
    truncated = (offset + len(sliced)) < total_chars
    payload: dict[str, Any] = {
        'id': doc.get('id'),
        'title': sanitize_text(doc.get('title', ''), config),
        'text': sliced,
        'offset': offset,
        'total_chars': total_chars,
        'truncated': truncated,
        'next_offset': (offset + len(sliced)) if truncated else None,
        'created_at': doc.get('createdAt'),
        'updated_at': doc.get('updatedAt'),
    }
    if action:
        payload['action'] = action
    return scrub_payload(payload, config)


def _bound_summary_list(items: list[dict[str, Any]], *, has_more: bool) -> dict[str, Any]:
    bounded: list[dict[str, Any]] = []
    used_chars = 64
    truncated = has_more
    for item in items:
        item_size = len(str(item))
        if bounded and used_chars + item_size > MAX_SEARCH_RESPONSE_CHARS:
            truncated = True
            break
        bounded.append(item)
        used_chars += item_size
    return {
        'documents': bounded,
        'count': len(bounded),
        'truncated': truncated,
    }


def _validate_doc_id(document_id: Any) -> str:
    if not isinstance(document_id, str):
        raise OutlineBrainError('Invalid document ID.', status_code=400, code='invalid_document_id')
    cleaned = document_id.strip()
    if not cleaned or _CONTROL_CHAR_RE.search(cleaned) or any(ch.isspace() for ch in cleaned):
        raise OutlineBrainError('Invalid document ID.', status_code=400, code='invalid_document_id')
    return cleaned


class OutlineBrainClient:
    """Thin async RPC client for Outline enforcing user-prefix isolation."""

    def __init__(
        self,
        config: OutlineBrainConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ):
        self.config = config
        self._transport = transport
        self._timeout = timeout

    async def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f'{self.config.base_url}/api/{endpoint}'
        headers = {
            'Authorization': f'Bearer {self.config.api_token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise OutlineBrainError(
                'Outline Brain request timed out.',
                status_code=504,
                code='outline_timeout',
            ) from exc
        except httpx.HTTPError as exc:
            log.warning('Outline Brain HTTP transport error for %s: %s', endpoint, type(exc).__name__)
            raise OutlineBrainError(
                'Outline Brain service is unavailable.',
                status_code=502,
                code='outline_unavailable',
            ) from exc

        if response.status_code == 404:
            raise OutlineBrainError('Document not found.', status_code=404, code='not_found')
        if response.status_code in {401, 403}:
            raise OutlineBrainError(
                'Outline Brain authorization failed.',
                status_code=502,
                code='outline_auth_failed',
            )
        if response.status_code >= 400:
            # Never expose raw HTTP body (may contain URLs or internal metadata).
            code = 'outline_request_failed'
            message = 'Outline Brain request failed.'
            if response.status_code == 400 and endpoint == 'documents.create' and not self.config.collection_id:
                code = 'collection_id_required'
                message = 'Outline Brain requires OUTLINE_BRAIN_COLLECTION_ID to create new documents.'
            raise OutlineBrainError(message, status_code=502, code=code)

        try:
            body = response.json()
        except ValueError as exc:
            raise OutlineBrainError(
                'Outline Brain returned an invalid response.',
                status_code=502,
                code='outline_invalid_response',
            ) from exc

        if not isinstance(body, dict):
            raise OutlineBrainError(
                'Outline Brain returned an invalid response.',
                status_code=502,
                code='outline_invalid_response',
            )
        return body

    async def _fetch_verified_doc(self, document_id: str, prefix: str) -> dict[str, Any]:
        body = await self._post('documents.info', {'id': document_id})
        doc = body.get('data')
        if not _is_accessible_doc(doc, prefix, self.config):
            raise OutlineBrainError(
                'Document not found or access denied.',
                status_code=403,
                code='access_denied',
            )
        return doc

    async def _scan_user_docs(
        self,
        prefix: str,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], bool]:
        matched: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        skipped = 0
        scan_offset = 0
        has_more = False

        for _ in range(MAX_SCAN_PAGES):
            req: dict[str, Any] = {
                'limit': SCAN_PAGE_SIZE,
                'offset': scan_offset,
                'sort': 'updatedAt',
                'direction': 'DESC',
            }
            if self.config.collection_id:
                req['collectionId'] = self.config.collection_id
            body = await self._post('documents.list', req)
            rows = body.get('data') or []
            if not isinstance(rows, list) or not rows:
                has_more = False
                break

            for doc in rows:
                if not _is_accessible_doc(doc, prefix, self.config):
                    continue
                doc_id = str(doc.get('id') or '')
                if not doc_id or doc_id in seen_ids:
                    continue
                seen_ids.add(doc_id)
                if skipped < offset:
                    skipped += 1
                    continue
                matched.append(doc)
                if len(matched) >= limit:
                    has_more = True
                    return matched, has_more

            if len(rows) < SCAN_PAGE_SIZE:
                has_more = False
                break
            pagination = body.get('pagination')
            if isinstance(pagination, dict) and pagination.get('nextPath') in (None, ''):
                has_more = False
                break
            scan_offset += len(rows)
            has_more = True

        return matched, has_more

    async def _find_user_doc_by_title(self, canonical_title: str, prefix: str) -> dict[str, Any] | None:
        target = canonical_title.strip().lower()
        scan_offset = 0
        for _ in range(MAX_SCAN_PAGES):
            req: dict[str, Any] = {
                'limit': SCAN_PAGE_SIZE,
                'offset': scan_offset,
                'sort': 'updatedAt',
                'direction': 'DESC',
            }
            if self.config.collection_id:
                req['collectionId'] = self.config.collection_id
            body = await self._post('documents.list', req)
            rows = body.get('data') or []
            if not isinstance(rows, list) or not rows:
                return None
            for doc in rows:
                if not _is_accessible_doc(doc, prefix, self.config):
                    continue
                if str(doc.get('title') or '').strip().lower() == target:
                    return doc
            if len(rows) < SCAN_PAGE_SIZE:
                return None
            pagination = body.get('pagination')
            if isinstance(pagination, dict) and pagination.get('nextPath') in (None, ''):
                return None
            scan_offset += len(rows)
        return None

    async def list_documents(self, user: dict | None, *, limit: int = DEFAULT_LIST_LIMIT, offset: int = 0) -> dict[str, Any]:
        slug = resolve_user_slug(user)
        prefix = user_doc_prefix(slug)
        safe_limit = _clamp_limit(limit)
        safe_offset = max(0, int(offset or 0))
        docs, has_more = await self._scan_user_docs(prefix, limit=safe_limit, offset=safe_offset)
        summaries = [_serialize_summary(doc, self.config) for doc in docs]
        return scrub_payload(_bound_summary_list(summaries, has_more=has_more), self.config)

    async def search_documents(
        self,
        user: dict | None,
        query: str,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> dict[str, Any]:
        slug = resolve_user_slug(user)
        prefix = user_doc_prefix(slug)
        clean_query = (query or '').strip()
        if not clean_query:
            return await self.list_documents(user, limit=limit, offset=0)

        safe_limit = _clamp_limit(limit)
        page_size = min(SCAN_PAGE_SIZE, max(25, safe_limit * 2))
        matched: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        scan_offset = 0
        has_more = False

        for _ in range(MAX_SCAN_PAGES):
            req: dict[str, Any] = {
                'query': clean_query,
                'limit': page_size,
                'offset': scan_offset,
                'includeArchived': False,
                'includeDrafts': True,
            }
            if self.config.collection_id:
                req['collectionId'] = self.config.collection_id
            body = await self._post('documents.search', req)
            rows = body.get('data') or []
            if not isinstance(rows, list) or not rows:
                has_more = False
                break

            for entry in rows:
                if not isinstance(entry, dict):
                    continue
                doc = entry.get('document') if isinstance(entry.get('document'), dict) else entry
                if not _is_accessible_doc(doc, prefix, self.config):
                    continue
                doc_id = str(doc.get('id') or '')
                if not doc_id or doc_id in seen_ids:
                    continue
                seen_ids.add(doc_id)
                excerpt = entry.get('context') if isinstance(entry.get('context'), str) else (doc.get('text') or '')
                matched.append(_serialize_summary(doc, self.config, excerpt=excerpt))
                if len(matched) >= safe_limit:
                    has_more = True
                    return scrub_payload(_bound_summary_list(matched, has_more=has_more), self.config)

            if len(rows) < page_size:
                has_more = False
                break
            pagination = body.get('pagination')
            if isinstance(pagination, dict) and pagination.get('nextPath') in (None, ''):
                has_more = False
                break
            scan_offset += len(rows)
            has_more = True

        return scrub_payload(_bound_summary_list(matched, has_more=has_more), self.config)

    async def read_document(
        self,
        user: dict | None,
        *,
        document_id: str = '',
        title: str = '',
        offset: int = 0,
        limit: int = DEFAULT_READ_LIMIT,
    ) -> dict[str, Any]:
        slug = resolve_user_slug(user)
        prefix = user_doc_prefix(slug)
        if offset < 0 or limit < 1 or limit > MAX_READ_LIMIT:
            raise OutlineBrainError(
                f'offset must be non-negative and limit must be between 1 and {MAX_READ_LIMIT}.',
                status_code=400,
                code='invalid_pagination',
            )

        clean_id = (document_id or '').strip()
        clean_title = (title or '').strip()
        if clean_id:
            safe_id = _validate_doc_id(clean_id)
            doc = await self._fetch_verified_doc(safe_id, prefix)
            return _serialize_document(doc, self.config, offset=offset, limit=limit)

        if not clean_title:
            raise OutlineBrainError(
                'Provide either document_id or title.',
                status_code=400,
                code='missing_identifier',
            )

        canonical_title = canonicalize_doc_title(clean_title, slug)
        candidate = await self._find_user_doc_by_title(canonical_title, prefix)
        if candidate is None or not candidate.get('id'):
            raise OutlineBrainError('Document not found or access denied.', status_code=404, code='not_found')

        # Re-fetch full document and re-verify prefix before returning content.
        doc = await self._fetch_verified_doc(str(candidate['id']), prefix)
        return _serialize_document(doc, self.config, offset=offset, limit=limit)

    async def upsert_document(
        self,
        user: dict | None,
        *,
        title: str = '',
        content: str = '',
        document_id: str = '',
        append: bool = False,
    ) -> dict[str, Any]:
        slug = resolve_user_slug(user)
        prefix = user_doc_prefix(slug)
        text = content if isinstance(content, str) else str(content)
        clean_id = (document_id or '').strip()
        clean_title = (title or '').strip()

        if clean_id:
            safe_id = _validate_doc_id(clean_id)
            # Fail-closed ownership verification BEFORE any update call.
            await self._fetch_verified_doc(safe_id, prefix)
            update_payload: dict[str, Any] = {
                'id': safe_id,
                'text': text,
                'append': bool(append),
                'publish': True,
            }
            if clean_title:
                update_payload['title'] = canonicalize_doc_title(clean_title, slug)
            body = await self._post('documents.update', update_payload)
            updated = body.get('data')
            if not _is_accessible_doc(updated, prefix, self.config):
                raise OutlineBrainError(
                    'Document update failed ownership verification.',
                    status_code=403,
                    code='access_denied',
                )
            return _serialize_document(updated, self.config, action='updated')

        if not clean_title:
            raise OutlineBrainError(
                'Provide title when creating or upserting a document without document_id.',
                status_code=400,
                code='missing_title',
            )
        canonical_title = canonicalize_doc_title(clean_title, slug)
        existing = await self._find_user_doc_by_title(canonical_title, prefix)
        if existing and existing.get('id'):
            existing_id = _validate_doc_id(str(existing['id']))
            await self._fetch_verified_doc(existing_id, prefix)
            body = await self._post(
                'documents.update',
                {
                    'id': existing_id,
                    'title': canonical_title,
                    'text': text,
                    'append': bool(append),
                    'publish': True,
                },
            )
            updated = body.get('data')
            if not _is_accessible_doc(updated, prefix, self.config):
                raise OutlineBrainError(
                    'Document update failed ownership verification.',
                    status_code=403,
                    code='access_denied',
                )
            return _serialize_document(updated, self.config, action='updated')

        create_payload: dict[str, Any] = {
            'title': canonical_title,
            'text': text,
            'publish': True,
        }
        if self.config.collection_id:
            create_payload['collectionId'] = self.config.collection_id
        body = await self._post('documents.create', create_payload)
        created = body.get('data')
        if not isinstance(created, dict):
            raise OutlineBrainError(
                'Outline Brain returned an invalid response.',
                status_code=502,
                code='outline_invalid_response',
            )
        return _serialize_document(created, self.config, action='created')


def _get_client() -> OutlineBrainClient:
    return OutlineBrainClient(_require_config())


async def outline_brain_list(
    limit: int = DEFAULT_LIST_LIMIT,
    offset: int = 0,
    __user__: dict = None,
) -> dict[str, Any]:
    """List the current user's private persistent context notes."""
    try:
        return await _get_client().list_documents(__user__, limit=limit, offset=offset)
    except OutlineBrainError as exc:
        return exc.to_result()


async def outline_brain_search(
    query: str,
    limit: int = DEFAULT_LIST_LIMIT,
    __user__: dict = None,
) -> dict[str, Any]:
    """Search the current user's private persistent context notes by keyword."""
    try:
        return await _get_client().search_documents(__user__, query, limit=limit)
    except OutlineBrainError as exc:
        return exc.to_result()


async def outline_brain_read(
    document_id: str = '',
    title: str = '',
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    __user__: dict = None,
) -> dict[str, Any]:
    """Read a bounded slice of one of the current user's private persistent context notes by ID or title."""
    try:
        return await _get_client().read_document(
            __user__,
            document_id=document_id,
            title=title,
            offset=offset,
            limit=limit,
        )
    except OutlineBrainError as exc:
        return exc.to_result()


async def outline_brain_upsert(
    title: str = '',
    content: str = '',
    document_id: str = '',
    append: bool = False,
    __user__: dict = None,
) -> dict[str, Any]:
    """Create or update one of the current user's private persistent context notes."""
    try:
        return await _get_client().upsert_document(
            __user__,
            title=title,
            content=content,
            document_id=document_id,
            append=append,
        )
    except OutlineBrainError as exc:
        return exc.to_result()


def get_outline_brain_tools() -> list[Callable]:
    """Return Outline Brain tool handlers when server env vars are configured."""
    if not is_outline_brain_configured():
        return []
    return [
        outline_brain_list,
        outline_brain_search,
        outline_brain_read,
        outline_brain_upsert,
    ]
