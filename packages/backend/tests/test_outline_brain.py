"""Unit tests for the scoped Outline Hidden Brain integration."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from weai.integrations import outline_brain as ob

OUTLINE_URL = 'https://outline.internal.example'
OUTLINE_TOKEN = 'ol_api_super_secret_token_12345'
COLLECTION_ID = 'col-brain-001'

ALICE = {'id': 'u-alice', 'username': 'Alice', 'email': 'alice@example.com', 'role': 'user'}
BOB = {'id': 'u-bob', 'username': 'bob', 'email': 'bob@example.com', 'role': 'user'}


class FakeOutlineServer:
    """In-memory Outline RPC mock with request recording."""

    def __init__(self, docs: list[dict[str, Any]] | None = None):
        self.docs: dict[str, dict[str, Any]] = {}
        for doc in docs or []:
            self.docs[doc['id']] = dict(doc)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.next_id = 100
        self.force_status: dict[str, tuple[int, Any]] = {}
        self.search_results: list[dict[str, Any]] | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.split('/api/', 1)[-1]
        payload = json.loads(request.content.decode('utf-8')) if request.content else {}
        self.calls.append((str(request.url), endpoint, payload))

        if endpoint in self.force_status:
            status, body = self.force_status[endpoint]
            if isinstance(body, str):
                return httpx.Response(status, text=body)
            return httpx.Response(status, json=body)

        if endpoint == 'documents.list':
            offset = int(payload.get('offset') or 0)
            limit = int(payload.get('limit') or 25)
            rows = list(self.docs.values())
            page = rows[offset : offset + limit]
            next_path = '/api/documents.list' if offset + limit < len(rows) else None
            return httpx.Response(200, json={'data': page, 'pagination': {'offset': offset, 'limit': limit, 'nextPath': next_path}})

        if endpoint == 'documents.search':
            if self.search_results is not None:
                return httpx.Response(200, json={'data': self.search_results, 'pagination': {'nextPath': None}})
            query = str(payload.get('query') or '').lower()
            matches = [
                {
                    'ranking': 1.0,
                    'context': doc.get('text', ''),
                    'document': doc,
                }
                for doc in self.docs.values()
                if query in doc.get('title', '').lower() or query in doc.get('text', '').lower()
            ]
            return httpx.Response(200, json={'data': matches, 'pagination': {'nextPath': None}})

        if endpoint == 'documents.info':
            doc = self.docs.get(str(payload.get('id') or ''))
            if not doc:
                return httpx.Response(404, json={'ok': False, 'error': 'not_found'})
            return httpx.Response(200, json={'data': doc})

        if endpoint == 'documents.create':
            self.next_id += 1
            doc_id = f'doc-{self.next_id}'
            doc = {
                'id': doc_id,
                'title': payload['title'],
                'text': payload.get('text', ''),
                'url': f'/doc/{doc_id}-secret',
                'urlId': f'uid-{doc_id}',
                'shareUrl': f'{OUTLINE_URL}/s/{doc_id}',
                'collectionId': payload.get('collectionId'),
                'createdAt': '2026-01-01T00:00:00Z',
                'updatedAt': '2026-01-01T00:00:00Z',
            }
            self.docs[doc_id] = doc
            return httpx.Response(200, json={'data': doc})

        if endpoint == 'documents.update':
            doc_id = str(payload['id'])
            doc = self.docs.get(doc_id)
            if not doc:
                return httpx.Response(404, json={'ok': False, 'error': 'not_found'})
            if 'title' in payload:
                doc['title'] = payload['title']
            if payload.get('append'):
                doc['text'] = f"{doc.get('text', '')}{payload.get('text', '')}"
            else:
                doc['text'] = payload.get('text', '')
            doc['updatedAt'] = '2026-01-02T00:00:00Z'
            return httpx.Response(200, json={'data': doc})

        return httpx.Response(404, json={'ok': False})


def _make_doc(
    doc_id: str,
    title: str,
    text: str = 'body',
    collection_id: str | None = COLLECTION_ID,
) -> dict[str, Any]:
    return {
        'id': doc_id,
        'title': title,
        'text': text,
        'url': f'/doc/{doc_id}-slug',
        'urlId': f'urlid-{doc_id}',
        'shareUrl': f'{OUTLINE_URL}/s/{doc_id}',
        'shareId': f'share-{doc_id}',
        'link': f'{OUTLINE_URL}/doc/{doc_id}',
        'href': f'{OUTLINE_URL}/doc/{doc_id}',
        'collectionId': collection_id,
        'createdAt': '2026-01-01T00:00:00Z',
        'updatedAt': '2026-01-01T00:00:00Z',
    }


def _configure(monkeypatch: pytest.MonkeyPatch, *, url: str = OUTLINE_URL, token: str = OUTLINE_TOKEN, collection: str | None = COLLECTION_ID):
    monkeypatch.setenv('OUTLINE_API_URL', url)
    monkeypatch.setenv('OUTLINE_API_TOKEN', token)
    if collection is None:
        monkeypatch.delenv('OUTLINE_BRAIN_COLLECTION_ID', raising=False)
    else:
        monkeypatch.setenv('OUTLINE_BRAIN_COLLECTION_ID', collection)


def _patch_client(monkeypatch: pytest.MonkeyPatch, server: FakeOutlineServer):
    def _factory() -> ob.OutlineBrainClient:
        return ob.OutlineBrainClient(ob._require_config(), transport=server.transport())

    monkeypatch.setattr(ob, '_get_client', _factory)


def _assert_no_url_leak(obj: Any):
    serialized = json.dumps(obj, ensure_ascii=False)
    assert OUTLINE_URL not in serialized
    assert 'outline.internal.example' not in serialized
    assert OUTLINE_TOKEN not in serialized
    assert '"url"' not in serialized.lower()
    assert '"urlid"' not in serialized.lower()
    assert '"shareurl"' not in serialized.lower()
    assert '"shareid"' not in serialized.lower()
    assert '"link"' not in serialized.lower()
    assert '"href"' not in serialized.lower()


# --- Disabled / Configuration ---


@pytest.mark.asyncio
async def test_disabled_when_env_unset(monkeypatch):
    monkeypatch.delenv('OUTLINE_API_URL', raising=False)
    monkeypatch.delenv('OUTLINE_API_TOKEN', raising=False)
    monkeypatch.delenv('OUTLINE_BRAIN_COLLECTION_ID', raising=False)

    assert ob.is_outline_brain_configured() is False
    assert ob.get_outline_brain_tools() == []

    for fn, kwargs in (
        (ob.outline_brain_list, {'__user__': ALICE}),
        (ob.outline_brain_search, {'query': 'notes', '__user__': ALICE}),
        (ob.outline_brain_read, {'document_id': 'doc-1', '__user__': ALICE}),
        (ob.outline_brain_upsert, {'title': 'notes', 'content': 'hi', '__user__': ALICE}),
    ):
        res = await fn(**kwargs)
        assert res['code'] == 'outline_brain_disabled'
        assert res['status'] == 503


@pytest.mark.parametrize('bad_url', ['', 'not-a-url', 'ftp://outline.example.com', 'javascript:alert(1)'])
def test_invalid_outline_url_disables_integration(monkeypatch, bad_url):
    _configure(monkeypatch, url=bad_url)
    assert ob.is_outline_brain_configured() is False
    assert ob.get_outline_brain_tools() == []


def test_configured_strips_trailing_api_path(monkeypatch):
    _configure(monkeypatch, url='https://outline.internal.example/api/')
    cfg = ob.get_outline_brain_config()
    assert cfg is not None
    assert cfg.base_url == 'https://outline.internal.example'


# --- Slug Resolution & Signature Safety ---


def test_resolve_user_slug_username_and_email_fallback():
    assert ob.resolve_user_slug({'username': 'Alice_Smith.Dev', 'email': 'other@example.com'}) == 'alice-smith-dev'
    assert ob.resolve_user_slug({'username': 'Nguyễn Đức', 'email': 'other@example.com'}) == 'nguyen-duc'
    assert ob.resolve_user_slug({'username': '', 'email': 'Jane.Doe+tag@example.com'}) == 'jane-doe-tag'
    assert ob.resolve_user_slug({'username': '   ---   ', 'email': 'fallback_user@example.com'}) == 'fallback-user'
    assert ob.resolve_user_slug({'email': 'only.email@example.com'}) == 'only-email'


@pytest.mark.parametrize(
    'bad_user',
    [
        None,
        {},
        {'username': '', 'email': ''},
        {'username': '!!!', 'email': '@@@example.com'},
        {'username': None, 'email': None},
    ],
)
def test_resolve_user_slug_fails_closed(bad_user):
    with pytest.raises(ob.OutlineBrainError) as exc_info:
        ob.resolve_user_slug(bad_user)
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == 'invalid_user_scope'


def test_tool_signatures_never_accept_caller_username_or_prefix():
    forbidden_params = {'username', 'user', 'slug', 'prefix', 'owner', 'collection_id'}
    for fn in (ob.outline_brain_list, ob.outline_brain_search, ob.outline_brain_read, ob.outline_brain_upsert):
        params = set(inspect.signature(fn).parameters.keys())
        assert not (params & forbidden_params), f'{fn.__name__} exposed {params & forbidden_params}'


# --- Cross-user Isolation (list / search / read) ---


@pytest.mark.asyncio
async def test_list_and_search_strictly_isolate_user_and_collection(monkeypatch):
    _configure(monkeypatch)
    server = FakeOutlineServer(
        [
            _make_doc('d1', 'weai-alice-project', 'secret alice roadmap'),
            _make_doc('d2', 'WEAI-ALICE-Preferences', 'prefers concise answers'),
            _make_doc('d3', 'weai-bob-project', 'secret bob roadmap'),
            _make_doc('d4', 'Company Handbook', 'secret company roadmap'),
            _make_doc('d5', 'weai-alice-other-col', 'wrong collection roadmap', collection_id='col-other'),
        ]
    )
    _patch_client(monkeypatch, server)

    listed = await ob.outline_brain_list(__user__=ALICE)
    assert [d['id'] for d in listed['documents']] == ['d1', 'd2']
    _assert_no_url_leak(listed)

    searched = await ob.outline_brain_search('roadmap', __user__=ALICE)
    assert [d['id'] for d in searched['documents']] == ['d1']
    _assert_no_url_leak(searched)

    # Bob sees only Bob's doc.
    bob_listed = await ob.outline_brain_list(__user__=BOB)
    assert [d['id'] for d in bob_listed['documents']] == ['d3']
    _assert_no_url_leak(bob_listed)


@pytest.mark.asyncio
async def test_list_paginates_past_other_users_docs(monkeypatch):
    _configure(monkeypatch)
    docs = [_make_doc(f'bob-{i}', f'weai-bob-note-{i}', 'bob') for i in range(105)]
    docs.append(_make_doc('alice-1', 'weai-alice-hidden-gem', 'found me'))
    server = FakeOutlineServer(docs)
    _patch_client(monkeypatch, server)

    listed = await ob.outline_brain_list(__user__=ALICE)
    assert [d['id'] for d in listed['documents']] == ['alice-1']


@pytest.mark.asyncio
async def test_read_blocks_cross_user_unprefixed_and_wrong_collection(monkeypatch):
    _configure(monkeypatch)
    server = FakeOutlineServer(
        [
            _make_doc('d-alice', 'WEAI-ALICE-Notes', 'alice private content'),
            _make_doc('d-bob', 'weai-bob-secret', 'bob top secret'),
            _make_doc('d-raw', 'Admin Credentials', 'admin top secret'),
            _make_doc('d-col', 'weai-alice-wrong-col', 'wrong collection', collection_id='col-other'),
        ]
    )
    _patch_client(monkeypatch, server)

    ok = await ob.outline_brain_read(document_id='d-alice', __user__=ALICE)
    assert ok['id'] == 'd-alice'
    assert ok['text'] == 'alice private content'
    _assert_no_url_leak(ok)

    # Read by unprefixed title resolves under user's own prefix.
    ok_by_title = await ob.outline_brain_read(title='Notes', __user__=ALICE)
    assert ok_by_title['id'] == 'd-alice'
    assert ok_by_title['text'] == 'alice private content'

    for denied_id in ('d-bob', 'd-raw', 'd-col'):
        denied = await ob.outline_brain_read(document_id=denied_id, __user__=ALICE)
        assert denied['status'] == 403
        assert 'top secret' not in json.dumps(denied)
        assert 'wrong collection' not in json.dumps(denied)
        assert 'weai-bob-secret' not in json.dumps(denied)
        assert 'Admin Credentials' not in json.dumps(denied)

    spoofed_title = await ob.outline_brain_read(title='weai-bob-secret', __user__=ALICE)
    assert spoofed_title['status'] == 403
    assert spoofed_title['code'] == 'title_prefix_violation'


# --- Create & Update (upsert) ---


@pytest.mark.asyncio
async def test_upsert_create_auto_prefixes_and_prevents_double_prefix(monkeypatch):
    _configure(monkeypatch)
    server = FakeOutlineServer()
    _patch_client(monkeypatch, server)

    created1 = await ob.outline_brain_upsert(title='Project Roadmap', content='v1', __user__=ALICE)
    assert created1['action'] == 'created'
    assert created1['title'] == 'weai-alice-Project Roadmap'
    _assert_no_url_leak(created1)

    # Verify collectionId was sent to Outline.
    create_calls = [payload for _u, ep, payload in server.calls if ep == 'documents.create']
    assert create_calls[-1]['collectionId'] == COLLECTION_ID

    # Calling with uppercase own prefix normalizes to lowercase prefix without double-prefixing.
    created2 = await ob.outline_brain_upsert(title='WEAI-ALICE-Preferences', content='dark mode', __user__=ALICE)
    assert created2['action'] == 'created'
    assert created2['title'] == 'weai-alice-Preferences'

    # Upserting same title updates existing doc instead of duplicating.
    updated = await ob.outline_brain_upsert(title='project roadmap', content=' v2', append=True, __user__=ALICE)
    assert updated['action'] == 'updated'
    assert updated['id'] == created1['id']
    assert updated['text'] == 'v1 v2'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'bad_title,expected_code',
    [
        ('weai-bob-secret', 'title_prefix_violation'),
        ('weai-alice2-spoof', 'title_prefix_violation'),
        ('weai-alice', 'title_prefix_violation'),
        ('weai-alice-', 'invalid_title'),
        ('../weai-bob-secret', 'invalid_title'),
        ('notes/subpage', 'invalid_title'),
        ('notes\\subpage', 'invalid_title'),
        ('bad\ntitle', 'invalid_title'),
        ('   ', 'missing_title'),
    ],
)
async def test_upsert_rejects_spoofed_or_invalid_titles(monkeypatch, bad_title, expected_code):
    _configure(monkeypatch)
    server = FakeOutlineServer()
    _patch_client(monkeypatch, server)

    res = await ob.outline_brain_upsert(title=bad_title, content='pwn', __user__=ALICE)
    assert res['code'] == expected_code
    assert not any(ep in {'documents.create', 'documents.update'} for _u, ep, _p in server.calls)


@pytest.mark.asyncio
async def test_upsert_update_verifies_existing_doc_ownership_before_update(monkeypatch):
    _configure(monkeypatch)
    server = FakeOutlineServer(
        [
            _make_doc('d-alice', 'weai-alice-notes', 'mine'),
            _make_doc('d-bob', 'weai-bob-notes', 'bob private'),
            _make_doc('d-unprefixed', 'Shared Policy', 'admin doc'),
        ]
    )
    _patch_client(monkeypatch, server)

    # Attempt to overwrite Bob's doc -> 403 and NO documents.update call.
    res_bob = await ob.outline_brain_upsert(document_id='d-bob', content='hacked', __user__=ALICE)
    assert res_bob['status'] == 403
    assert server.docs['d-bob']['text'] == 'bob private'
    assert not any(ep == 'documents.update' for _u, ep, _p in server.calls)

    # Attempt to overwrite unprefixed doc -> 403 and NO documents.update call.
    res_raw = await ob.outline_brain_upsert(document_id='d-unprefixed', content='hacked', __user__=ALICE)
    assert res_raw['status'] == 403
    assert server.docs['d-unprefixed']['text'] == 'admin doc'
    assert not any(ep == 'documents.update' for _u, ep, _p in server.calls)

    # Attempt to rename Alice's own doc into Bob's namespace -> 403 and NO documents.update call.
    res_rename = await ob.outline_brain_upsert(
        document_id='d-alice', title='weai-bob-hijack', content='hi', __user__=ALICE
    )
    assert res_rename['status'] == 403
    assert server.docs['d-alice']['title'] == 'weai-alice-notes'
    assert not any(ep == 'documents.update' for _u, ep, _p in server.calls)

    # Updating Alice's own doc succeeds.
    res_ok = await ob.outline_brain_upsert(document_id='d-alice', content='updated mine', __user__=ALICE)
    assert res_ok['action'] == 'updated'
    assert res_ok['text'] == 'updated mine'


# --- URL Stripping & Bounding ---


@pytest.mark.asyncio
async def test_url_and_token_stripping_across_all_outputs(monkeypatch):
    _configure(monkeypatch, url='https://outline.internal.example/api')
    dirty_text = (
        f'See [Architecture]({OUTLINE_URL}/doc/arch-abc123) and raw link '
        f'{OUTLINE_URL}/api/documents.info plus bare {OUTLINE_URL} '
        f'and leaked token {OUTLINE_TOKEN}.'
    )
    server = FakeOutlineServer([_make_doc('d1', 'weai-alice-links', dirty_text)])
    _patch_client(monkeypatch, server)

    read_res = await ob.outline_brain_read(document_id='d1', __user__=ALICE)
    _assert_no_url_leak(read_res)
    assert 'Architecture' in read_res['text']
    assert 'arch-abc123' not in read_res['text']

    search_res = await ob.outline_brain_search('Architecture', __user__=ALICE)
    _assert_no_url_leak(search_res)

    # Ensure RPC call didn't produce /api/api/
    assert all('/api/api/' not in url for url, _ep, _p in server.calls)


@pytest.mark.asyncio
async def test_read_and_search_bound_output(monkeypatch):
    _configure(monkeypatch)
    big_text = 'A' * 25_000
    server = FakeOutlineServer([_make_doc('d-big', 'weai-alice-big', big_text)])
    _patch_client(monkeypatch, server)

    first = await ob.outline_brain_read(document_id='d-big', offset=0, limit=20_000, __user__=ALICE)
    assert len(first['text']) == 20_000
    assert first['total_chars'] == 25_000
    assert first['truncated'] is True
    assert first['next_offset'] == 20_000

    second = await ob.outline_brain_read(document_id='d-big', offset=20_000, limit=20_000, __user__=ALICE)
    assert len(second['text']) == 5_000
    assert second['truncated'] is False
    assert second['next_offset'] is None

    too_big = await ob.outline_brain_read(document_id='d-big', limit=25_000, __user__=ALICE)
    assert too_big['code'] == 'invalid_pagination'

    search_res = await ob.outline_brain_search('AAAA', __user__=ALICE)
    assert len(search_res['documents'][0]['excerpt']) <= ob.MAX_EXCERPT_CHARS + 3


# --- Error Handling ---


@pytest.mark.asyncio
async def test_http_errors_do_not_leak_raw_body_or_secrets(monkeypatch):
    _configure(monkeypatch, collection=None)
    server = FakeOutlineServer()
    server.force_status['documents.create'] = (400, f'collectionId missing at {OUTLINE_URL} token={OUTLINE_TOKEN}')
    _patch_client(monkeypatch, server)

    create_err = await ob.outline_brain_upsert(title='note', content='hi', __user__=ALICE)
    assert create_err['code'] == 'collection_id_required'
    _assert_no_url_leak(create_err)

    server.force_status['documents.list'] = (500, f'internal error at {OUTLINE_URL} token={OUTLINE_TOKEN}')
    list_err = await ob.outline_brain_list(__user__=ALICE)
    assert list_err['code'] == 'outline_request_failed'
    _assert_no_url_leak(list_err)


# --- Registry & Compose Wiring ---


def test_tool_lifecycle_marks_only_readonly_brain_tools_safe():
    from weai.agent_runtime.tool_lifecycle import _SAFE_BUILTINS

    assert ob.OUTLINE_BRAIN_READONLY_TOOL_NAMES.issubset(_SAFE_BUILTINS)
    assert 'outline_brain_upsert' not in _SAFE_BUILTINS


def test_compose_yaml_passes_outline_env_with_empty_defaults():
    compose_text = (Path(__file__).parents[3] / 'compose.yaml').read_text(encoding='utf-8')
    assert 'OUTLINE_API_URL: ${OUTLINE_API_URL:-}' in compose_text
    assert 'OUTLINE_API_TOKEN: ${OUTLINE_API_TOKEN:-}' in compose_text
    assert 'OUTLINE_BRAIN_COLLECTION_ID: ${OUTLINE_BRAIN_COLLECTION_ID:-}' in compose_text


def test_email_fallback_used_when_username_empty_end_to_end(monkeypatch):
    """End-to-end check that slug falls back to email prefix via asyncio.run."""
    import asyncio

    _configure(monkeypatch)
    server = FakeOutlineServer([_make_doc('d-email', 'weai-jane-doe-memo', 'hello jane')])
    _patch_client(monkeypatch, server)

    user_no_username = {'id': 'u-jane', 'username': '', 'email': 'jane.doe@example.com', 'role': 'user'}
    listed = asyncio.run(ob.outline_brain_list(__user__=user_no_username))
    assert [d['id'] for d in listed['documents']] == ['d-email']
