"""Exercise the V2 principal dependency and deduplicated document route contracts."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.persistence.v2.models import V2Base
from weai.persistence.v2.models.canonical import WeAIDocumentParagraph, WeAIDocumentSection, WeAIWorkbookCell, WeAIWorkbookSheet
from weai.persistence.v2.models.core import WeAIActiveIndex, WeAIDocument, WeAIDocumentRevision, WeAIIndexBuild
from weai.persistence.v2.routers import router as v2_router
from weai.persistence.v2.routers.deps import get_current_principal, get_v2_db
from weai.persistence.v2.routers.documents import (
    ReadRangeRequest,
    ReadSpreadsheetRangeRequest,
    SearchDocumentRequest,
    inspect_document_endpoint,
    read_range_endpoint,
    read_spreadsheet_range_endpoint,
    search_document_endpoint,
)


@pytest.fixture
def principal_app():
    source = Path(__file__).parents[1] / 'weai/persistence/v2/routers/deps.py'
    tree = ast.parse(source.read_text())
    declaration = next(
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == 'get_current_principal'
    )

    async def verified_user(request: Request):
        if request.headers.get('Authorization') != 'Bearer valid-test-session':
            raise HTTPException(401, 'Authentication required')
        return SimpleNamespace(id='authenticated-user')

    namespace = {'Depends': Depends, 'get_verified_user': verified_user, 'Request': Request}
    exec(compile(ast.Module(body=[declaration], type_ignores=[]), str(source), 'exec'), namespace)
    principal = namespace['get_current_principal']
    app = FastAPI()

    @app.get('/principal')
    async def identity(user_id: str = Depends(principal)):
        return {'id': user_id}

    return app


@pytest.mark.asyncio
@pytest.mark.parametrize('headers', [{}, {'X-User-Id': 'victim'}, {'Authorization': 'Bearer invalid', 'X-User-Id': 'victim'}])
async def test_v2_requires_verified_authentication(principal_app, headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=principal_app), base_url='http://test') as client:
        response = await client.get('/principal', headers=headers)
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_v2_ignores_spoofed_identity_for_authenticated_users(principal_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=principal_app), base_url='http://test') as client:
        response = await client.get('/principal', headers={
            'Authorization': 'Bearer valid-test-session', 'X-User-Id': 'victim'
        })
    assert response.status_code == 200
    assert response.json() == {'id': 'authenticated-user'}


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint_name', [
    'inspect_document_endpoint',
    'read_spreadsheet_range_endpoint',
    'read_range_endpoint',
    'search_document_endpoint',
])
async def test_document_reads_check_permission_before_loading_content(endpoint_name):
    """All document read/search endpoints check principal permission before querying revisions or index content."""
    doc_id = uuid.uuid4()
    document = SimpleNamespace(
        id=doc_id,
        tenant_id='default',
        owner_id='owner-user',
        format_type='xlsx',
        is_archived=False,
        current_revision_id=uuid.uuid4(),
    )
    empty_grants = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    db = SimpleNamespace(
        get=AsyncMock(return_value=document),
        execute=AsyncMock(return_value=empty_grants),
    )

    with pytest.raises(HTTPException) as error:
        if endpoint_name == 'inspect_document_endpoint':
            await inspect_document_endpoint(document_id=str(doc_id), db=db, principal='unauthorized-user')
        elif endpoint_name == 'read_spreadsheet_range_endpoint':
            await read_spreadsheet_range_endpoint(
                document_id=str(doc_id),
                body=ReadSpreadsheetRangeRequest(range='A1:B2'),
                db=db,
                principal='unauthorized-user',
            )
        elif endpoint_name == 'read_range_endpoint':
            await read_range_endpoint(
                document_id=str(doc_id),
                body=ReadRangeRequest(start=0, end=10),
                db=db,
                principal='unauthorized-user',
            )
        else:
            await search_document_endpoint(
                document_id=str(doc_id),
                body=SearchDocumentRequest(query='test'),
                db=db,
                principal='unauthorized-user',
            )

    assert error.value.status_code == 403
    # Only the document lookup occurred before permission denial; revision/build were never fetched.
    db.get.assert_awaited_once()


@pytest.mark.asyncio
async def test_spreadsheet_rejects_a_sheet_from_another_build():
    doc_id = uuid.uuid4()
    rev_id = uuid.uuid4()
    build_id = uuid.uuid4()
    foreign_sheet_id = uuid.uuid4()
    document = SimpleNamespace(
        id=doc_id,
        tenant_id='default',
        owner_id='owner',
        format_type='xlsx',
        is_archived=False,
        current_revision_id=rev_id,
    )
    revision = SimpleNamespace(id=rev_id, revision_no=1, checksum_sha256='a' * 64)
    build = SimpleNamespace(id=build_id, build_state='READY')
    foreign_sheet = SimpleNamespace(id=foreign_sheet_id, index_build_id=uuid.uuid4())
    active_res = SimpleNamespace(scalar_one_or_none=lambda: SimpleNamespace(active_build_id=build_id))
    db = SimpleNamespace(
        get=AsyncMock(side_effect=[document, revision, build, foreign_sheet]),
        execute=AsyncMock(return_value=active_res),
    )

    with pytest.raises(HTTPException) as error:
        await read_spreadsheet_range_endpoint(
            document_id=str(doc_id),
            db=db,
            principal='owner',
            body=ReadSpreadsheetRangeRequest(sheet_id=str(foreign_sheet_id), range='A1:B2'),
        )
    assert error.value.status_code == 404
    assert 'Worksheet' in error.value.detail['message']


@pytest.mark.asyncio
async def test_deduplicated_document_routes_contract_and_v2_aliases(tmp_path):
    """Route handlers delegate to canonical v2/tools and preserve both /documents and /v2/documents paths."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'v2_routes_contract.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(V2Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    doc_id = uuid.uuid4()
    rev_id = uuid.uuid4()
    build_id = uuid.uuid4()
    sheet_id = uuid.uuid4()
    sec_id = uuid.uuid4()

    async with factory() as session:
        session.add_all([
            WeAIDocument(
                id=doc_id,
                tenant_id='default',
                name='summary.xlsx',
                owner_id='owner-1',
                mime_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                format_type='xlsx',
                current_revision_id=rev_id,
                current_revision_no=1,
            ),
            WeAIDocumentRevision(
                id=rev_id,
                document_id=doc_id,
                revision_no=1,
                object_key=f'v2/objects/{doc_id}/rev1.xlsx',
                checksum_sha256='c' * 64,
                byte_size=128,
                commit_status='COMMITTED',
                committed_by='owner-1',
            ),
            WeAIIndexBuild(
                id=build_id,
                document_id=doc_id,
                revision_id=rev_id,
                source_checksum_sha256='c' * 64,
                parser_version='v2.0',
                chunker_version='v2.0',
                schema_version='v2.0',
                manifest_hash='d' * 64,
                build_state='READY',
                coverage_proof={'parser_complete': True},
            ),
            WeAIActiveIndex(revision_id=rev_id, document_id=doc_id, active_build_id=build_id, generation=1),
            WeAIWorkbookSheet(
                id=sheet_id,
                index_build_id=build_id,
                sheet_name='Sheet1',
                sheet_order=0,
                visibility='visible',
                max_row=5,
                max_col=2,
            ),
            WeAIWorkbookCell(
                id=uuid.uuid4(),
                index_build_id=build_id,
                sheet_id=sheet_id,
                row_idx=1,
                col_idx=1,
                cell_coordinate='A1',
                data_type='s',
                raw_value='Quarterly Revenue',
                cached_value='Quarterly Revenue',
                cached_value_state='VALID',
            ),
            WeAIDocumentSection(id=sec_id, index_build_id=build_id, section_order=1),
            WeAIDocumentParagraph(id=uuid.uuid4(), section_id=sec_id, paragraph_order=1, raw_text='Paragraph 1'),
        ])
        await session.commit()

    app = FastAPI()
    app.include_router(v2_router, prefix='/api/v1/agent-runtime')

    async def _override_db():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_v2_db] = _override_db
    app.dependency_overrides[get_current_principal] = lambda: 'owner-1'

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for prefix in ('/api/v1/agent-runtime/documents', '/api/v1/agent-runtime/v2/documents'):
                r_inspect = await client.get(f'{prefix}/{doc_id}/inspect')
                assert r_inspect.status_code == 200
                assert r_inspect.json()['data']['sheets'][0]['sheet_name'] == 'Sheet1'

                r_sheet = await client.post(
                    f'{prefix}/{doc_id}/read-spreadsheet-range',
                    json={'sheet_name': 'Sheet1', 'range': 'A1:A1'},
                )
                assert r_sheet.status_code == 200
                assert r_sheet.json()['data']['cells'][0]['raw_value'] == 'Quarterly Revenue'

                r_range = await client.post(
                    f'{prefix}/{doc_id}/read-range',
                    json={'start': 0, 'end': 10},
                )
                assert r_range.status_code == 200

                r_search = await client.post(
                    f'{prefix}/{doc_id}/search',
                    json={'query': 'Quarterly'},
                )
                assert r_search.status_code == 200
                assert r_search.json()['data']['total_matches'] == 1
    finally:
        await engine.dispose()
