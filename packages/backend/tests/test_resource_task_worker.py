import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.documents.models import (
    Document,
    DocumentChunk,
    Folder,
    ResourceTask,
    Revision,
    now,
)


@pytest.mark.asyncio
async def test_worker_reclaims_expired_resource_task_lease_after_restart(monkeypatch):
    from weai.documents import worker

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Document.metadata.create_all(
                sync,
                tables=[Folder.__table__, Document.__table__, ResourceTask.__table__],
            )
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)

    async with sessions() as db:
        db.add(
            Document(
                id='doc-1',
                owner_id='alice',
                filename='report.txt',
                mime_type='text/plain',
                current_revision=1,
            )
        )
        db.add(
            ResourceTask(
                id='task-1',
                document_id='doc-1',
                owner_id='alice',
                chat_id='chat-1',
                revision=1,
                status='processing',
                lease_until=now() - dt.timedelta(minutes=1),
                checkpoint={'items': [], 'reduced': []},
            )
        )
        await db.commit()

    claimed_id = await worker.claim_resource_task()
    assert claimed_id == 'task-1'
    async with sessions() as db:
        task = (await db.execute(select(ResourceTask).where(ResourceTask.id == 'task-1'))).scalar_one()
        lease_until = task.lease_until
        if lease_until.tzinfo is None:
            lease_until = lease_until.replace(tzinfo=dt.UTC)
        assert task.status == 'processing'
        assert lease_until > now()

    await engine.dispose()


@pytest.mark.asyncio
async def test_worker_processes_and_persists_one_summary_checkpoint(monkeypatch):
    from weai.documents import resource_tasks, worker

    async def summarize(text):
        return f'summary:{text}'

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Document.metadata.create_all(
                sync,
                tables=[
                    Folder.__table__,
                    Document.__table__,
                    Revision.__table__,
                    DocumentChunk.__table__,
                    ResourceTask.__table__,
                ],
            )
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)
    monkeypatch.setattr(resource_tasks, 'summarize_with_provider', summarize)

    async with sessions() as db:
        db.add_all(
            [
                Document(
                    id='doc-worker',
                    owner_id='alice',
                    filename='worker.txt',
                    mime_type='text/plain',
                    current_revision=1,
                ),
                Revision(
                    id='rev-worker',
                    document_id='doc-worker',
                    number=1,
                    object_key='worker',
                    sha256='c' * 64,
                    size=8,
                ),
                DocumentChunk(
                    id='chunk-worker',
                    document_id='doc-worker',
                    revision=1,
                    ordinal=0,
                    source_kind='text',
                    section='document',
                    start_offset=0,
                    end_offset=8,
                    content='evidence',
                ),
                ResourceTask(
                    id='task-worker',
                    document_id='doc-worker',
                    owner_id='alice',
                    revision=1,
                    status='pending',
                    phase='chunks',
                    next_ordinal=0,
                    next_group=0,
                    level=0,
                    total_units=1,
                    completed_units=0,
                    checkpoint={'items': [], 'reduced': []},
                    cancel_requested=False,
                ),
            ]
        )
        await db.commit()

    assert await worker.claim_resource_task() == 'task-worker'
    await worker.process_resource_task_job('task-worker')

    async with sessions() as db:
        task = (await db.execute(select(ResourceTask).where(ResourceTask.id == 'task-worker'))).scalar_one()
        assert task.status == 'pending'
        assert task.next_ordinal == 1
        assert task.completed_units == 1
        assert task.lease_until is None
        assert task.checkpoint['items'] == [{'summary': 'summary:evidence', 'evidence_ids': ['chunk-worker']}]

    await engine.dispose()


async def _description_worker_database(monkeypatch):
    from weai.documents import worker

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Document.metadata.create_all(
                sync,
                tables=[Folder.__table__, Document.__table__, Revision.__table__],
            )
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(worker, 'AsyncSessionLocal', sessions)
    monkeypatch.setattr(worker, 'ObjectStore', lambda: object())

    async def load_revision_content(_store, _revision):
        return b'large-document-fixture'

    monkeypatch.setattr(worker, 'get_verified_revision_content', load_revision_content)
    monkeypatch.setattr(worker, 'extract_text', lambda _content, _filename: 'x' * 24_000)
    async with sessions() as db:
        db.add(
            Document(
                id='doc-description',
                owner_id='alice',
                filename='large.txt',
                mime_type='text/plain',
                current_revision=1,
                description_next_attempt_at=now(),
            )
        )
        db.add(
            Revision(
                id='rev-description',
                document_id='doc-description',
                number=1,
                object_key='large',
                sha256='d' * 64,
                size=24_000,
            )
        )
        await db.commit()
    return engine, sessions


@pytest.mark.asyncio
async def test_description_provider_receives_bounded_source_text(monkeypatch):
    from weai.documents import resource_tasks, worker

    engine, sessions = await _description_worker_database(monkeypatch)
    submitted = []

    async def describe(messages, *, max_tokens, temperature=0.1):
        submitted.append(messages[-1]['content'])
        return 'A bounded description.'

    monkeypatch.setattr(resource_tasks, 'call_provider', describe)
    await worker.process_description('doc-description')

    async with sessions() as db:
        document = await db.get(Document, 'doc-description')
        assert document.description_status == 'complete'
        assert document.description == 'A bounded description.'
    assert len(submitted) == 1
    assert len(submitted[0]) <= 8_000
    await engine.dispose()


@pytest.mark.asyncio
async def test_description_context_rejection_is_terminal_until_manual_retry(monkeypatch):
    from fastapi import HTTPException

    from weai.documents import resource_tasks, worker

    engine, sessions = await _description_worker_database(monkeypatch)
    submitted = []

    async def reject_context(messages, *, max_tokens, temperature=0.1):
        submitted.append(messages[-1]['content'])
        raise HTTPException(
            status_code=413,
            detail={
                'code': 'model_context_budget_exceeded',
                'message': 'The supplied request does not fit the configured model context.',
            },
        )

    monkeypatch.setattr(resource_tasks, 'call_provider', reject_context)
    assert await worker.claim_description() == 'doc-description'
    await worker.process_description('doc-description')

    async with sessions() as db:
        document = await db.get(Document, 'doc-description')
        assert document.description_status == 'failed_permanent'
        assert document.description_attempts == 1
    assert len(submitted) == 1
    assert await worker.claim_description() is None
    await engine.dispose()


class _StopLoopError(BaseException):
    """Sentinel BaseException to break out of worker.run() cleanly in tests."""


@pytest.mark.asyncio
async def test_worker_run_disposes_pool_and_backs_off_on_transient_db_disconnect(monkeypatch):
    from sqlalchemy.exc import DBAPIError, OperationalError

    from weai.documents import worker

    disposed = 0
    sleep_calls = []
    warnings = []
    exceptions = []

    async def fake_dispose():
        nonlocal disposed
        disposed += 1

    class _FakeEngine:
        async def dispose(self):
            await fake_dispose()

    invalidated = DBAPIError('SELECT 1', {}, RuntimeError('eof'), connection_invalidated=True)
    outcomes = iter(
        [
            OperationalError('SELECT 1', {}, RuntimeError('server closed the connection unexpectedly')),
            invalidated,
            OperationalError('SELECT 1', {}, RuntimeError('eof again')),
            OperationalError('SELECT 1', {}, RuntimeError('eof fourth')),
            (False, 300.0, 60.0),
            OperationalError('SELECT 1', {}, RuntimeError('eof after recovery')),
            _StopLoopError(),
        ]
    )

    async def fake_cycle(_loop_time, _next_cleanup, _next_backfill):
        item = next(outcomes)
        if isinstance(item, BaseException):
            raise item
        return item

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(worker, 'async_engine', _FakeEngine())
    monkeypatch.setattr(worker, '_run_worker_cycle', fake_cycle)
    monkeypatch.setattr(worker.asyncio, 'sleep', fake_sleep)
    monkeypatch.setattr(worker.log, 'warning', lambda msg, *args: warnings.append(msg % args))
    monkeypatch.setattr(worker.log, 'exception', lambda msg, *args: exceptions.append(msg % args))

    with pytest.raises(_StopLoopError):
        await worker.run()

    assert disposed == 5
    assert sleep_calls == [1, 2, 5, 5, 1, 1]
    assert len(warnings) == 5
    assert exceptions == []


@pytest.mark.asyncio
async def test_worker_run_logs_exception_without_disposing_pool_on_non_db_error(monkeypatch):
    from weai.documents import worker

    disposed = 0
    sleep_calls = []
    warnings = []
    exceptions = []

    class _FakeEngine:
        async def dispose(self):
            nonlocal disposed
            disposed += 1

    outcomes = iter([RuntimeError('unexpected bug'), _StopLoopError()])

    async def fake_cycle(_loop_time, _next_cleanup, _next_backfill):
        item = next(outcomes)
        if isinstance(item, BaseException):
            raise item
        return item

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(worker, 'async_engine', _FakeEngine())
    monkeypatch.setattr(worker, '_run_worker_cycle', fake_cycle)
    monkeypatch.setattr(worker.asyncio, 'sleep', fake_sleep)
    monkeypatch.setattr(worker.log, 'warning', lambda msg, *args: warnings.append(msg % args))
    monkeypatch.setattr(worker.log, 'exception', lambda msg, *args: exceptions.append(msg % args))

    with pytest.raises(_StopLoopError):
        await worker.run()

    assert disposed == 0
    assert sleep_calls == [1]
    assert warnings == []
    assert exceptions == ['Worker cycle failed; will retry']
