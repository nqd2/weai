import asyncio
import base64
import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest
from docx import Document as WordDocument
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.documents import worker
from weai.documents.drive import DriveClient, DriveError, sheet_range
from weai.documents.models import (
    Document,
    DocumentChunk,
    Folder,
    Preview,
    ResourceIndexJob,
    Revision,
    RevisionApproval,
    RevisionOutbox,
    SyncJob,
    now,
)
from weai.documents.service import commit_preview, create_document, create_preview, owned_document


class MemoryStore:
    def __init__(self):
        self.objects = {}

    async def put(self, key, content, mime_type):
        self.objects[key] = content

    async def get(self, key):
        return self.objects[key]


@pytest.mark.asyncio
async def test_native_rest_write_path_is_retired():
    client = DriveClient('fake-token')
    try:
        for mime in ('document', 'spreadsheet', 'presentation'):
            with pytest.raises(DriveError, match='Revision Service MCP bridge'):
                await client.apply_native('file-id', 'application/vnd.google-apps.' + mime,
                                          [{'op': 'append_paragraph', 'text': 'Unsafe'}], 'rev-1')
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_drive_download_stops_after_byte_limit():
    client = DriveClient('fake-token')

    class Response:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_bytes(self):
            yield b'1234'
            yield b'5678'

    class HttpClient:
        def stream(self, *args, **kwargs):
            return Response()

        async def aclose(self):
            return None

    client.client = HttpClient()
    try:
        with pytest.raises(DriveError, match='exceeds 5 byte limit'):
            await client.request_content_limited('GET', 'https://example.invalid/file', 5)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_preview_commit_is_idempotent_and_owned():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Document.metadata.create_all(
            sync, tables=[Folder.__table__, Document.__table__, Revision.__table__, RevisionApproval.__table__, RevisionOutbox.__table__, ResourceIndexJob.__table__, DocumentChunk.__table__, Preview.__table__, SyncJob.__table__]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = MemoryStore()
    from io import BytesIO

    word = WordDocument()
    word.add_paragraph('Before')
    data = BytesIO()
    word.save(data)
    async with sessions() as db:
        doc = await create_document(db, store, 'owner', 'test.docx', data.getvalue())
        assert doc.mime_type == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        with pytest.raises(HTTPException) as error:
            await owned_document(db, doc.id, 'other')
        assert error.value.status_code == 404
        preview = await create_preview(db, doc, 'owner', [{'op': 'replace_text', 'find': 'Before', 'replace': 'After'}])
        from weai.documents.service import build_preview
        await build_preview(db, store, preview)
        assert preview.artifact_sha256 in preview.preview_key
        assert preview.patch_hash == __import__(
            'weai.documents.revision_service', fromlist=['compute_patch_hash']
        ).compute_patch_hash(
            base_revision=preview.base_revision,
            base_sha256=preview.base_sha256,
            operations=preview.operations,
            artifact_sha256=preview.artifact_sha256,
        )
        approval = {'base_revision': preview.base_revision, 'base_sha256': preview.base_sha256,
                    'artifact_sha256': preview.artifact_sha256, 'patch_hash': preview.patch_hash}
        first_revision, first_job = await commit_preview(db, store, 'owner', preview.id, approval=approval)
        second_revision, second_job = await commit_preview(db, store, 'owner', preview.id)
        assert first_revision.id == second_revision.id
        assert first_job is second_job is None
        assert first_job is None  # Personal Folder revisions stay local until Drive sync is implemented.
        assert doc.current_revision == 2
        assert len((await db.execute(select(SyncJob))).scalars().all()) == 0
        index_jobs = list((await db.execute(select(ResourceIndexJob).where(
            ResourceIndexJob.document_id == doc.id,
        ).order_by(ResourceIndexJob.revision))).scalars().all())
        assert [(item.revision, item.status) for item in index_jobs] == [(1, 'pending'), (2, 'pending')]

    await engine.dispose()


@pytest.mark.asyncio
async def test_historical_unbound_sync_jobs_fail_closed_without_an_owner_token(monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as c:
        await c.run_sync(lambda s: Document.metadata.create_all(s, tables=[Document.__table__, Revision.__table__, SyncJob.__table__]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        db.add(Document(id='doc', owner_id='owner', filename='report.docx', mime_type='application/test', current_revision=2))
        db.add(Revision(id='revision', document_id='doc', number=2, object_key='unused', sha256='x', size=1))
        db.add(SyncJob(id='job', document_id='doc', revision_id='revision', status='pending'))
        await db.commit()
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)
    await worker.process_sync('job')
    async with sessions() as db:
        job = await db.get(SyncJob, 'job')
        assert job.status == 'blocked'
        assert 'no approving actor' in job.error
    await engine.dispose()


@pytest.mark.asyncio
async def test_sync_jobs_wait_for_earlier_revision(monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Document.metadata.create_all(
            sync, tables=[Document.__table__, Revision.__table__, DocumentChunk.__table__, SyncJob.__table__]))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    doc_id, first_revision, second_revision = str(uuid4()), str(uuid4()), str(uuid4())
    first_job, second_job = str(uuid4()), str(uuid4())
    async with sessions() as db:
        db.add(Document(id=doc_id, owner_id='owner', filename='test.docx', mime_type='application/test', current_revision=3))
        db.add_all([
            Revision(id=first_revision, document_id=doc_id, number=2, object_key='first', sha256='x', size=1),
            Revision(id=second_revision, document_id=doc_id, number=3, object_key='second', sha256='y', size=1),
            SyncJob(id=first_job, document_id=doc_id, revision_id=first_revision, status='failed',
                    attempts=1, next_attempt_at=now() + timedelta(hours=1)),
            SyncJob(id=second_job, document_id=doc_id, revision_id=second_revision, status='pending'),
        ])
        await db.commit()
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)
    assert await worker.claim_sync() is None
    async with sessions() as db:
        job = (await db.execute(select(SyncJob).where(SyncJob.id == first_job))).scalar_one()
        job.next_attempt_at = now() - timedelta(seconds=1)
        await db.commit()
    assert await worker.claim_sync() == first_job
    async with sessions() as db:
        job = (await db.execute(select(SyncJob).where(SyncJob.id == first_job))).scalar_one()
        job.status = 'synced'
        await db.commit()
    assert await worker.claim_sync() == second_job
    await engine.dispose()
