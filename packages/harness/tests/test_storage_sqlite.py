"""Unit tests for SqliteStoragePlugin and LocalArtifactPlugin."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from harness.kernel.context import Context
from harness.plugins.artifacts_local import (
    ArtifactAccessError,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    LocalArtifactPlugin,
    LocalArtifactStore,
)
from harness.plugins.storage_sqlite.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    LeaseConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    StaleFenceError,
    StorageAccessError,
)
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.storage_sqlite.store import SqliteStorageStore
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.types import (
    Checkpoint,
    ConversationEngineBinding,
    MemoryEntry,
    RunBinding,
    RunStatus,
    SurfaceOp,
)


def _conv_binding(version: str = 'v1') -> ConversationEngineBinding:
    return ConversationEngineBinding(engine_type='harness.loop', engine_version=version)


def _run_binding(version: str = 'v1', run_suffix: str = '1') -> RunBinding:
    return RunBinding(
        engine_type='harness.loop',
        engine_version=version,
        engine_run_id=f'er-{run_suffix}',
        engine_thread_id=f'et-{run_suffix}',
        tool_contract_version='tc-1',
        skill_snapshot_version='sk-1',
    )


async def _seed_session_and_run(
    store: SqliteStorageStore,
    *,
    session_id: str = 'sess-1',
    run_id: str = 'run-1',
    owner_id: str = 'user-1',
    idem_key: str = 'idem-1',
) -> RunStatus:
    await store.create_or_get_session(session_id, owner_id=owner_id, binding=_conv_binding())
    return await store.create_or_get_run(
        run_id,
        session_id=session_id,
        owner_id=owner_id,
        binding=_run_binding(),
        idempotency_key=idem_key,
        request_hash='req-hash-1',
    )


async def test_plugin_mount_wal_schema_and_lifo_dispose(tmp_path: Path) -> None:
    db_path = tmp_path / 'harness.sqlite3'
    ctx = Context()
    scope = await ctx.plugin(SqliteStoragePlugin(), {'db_path': db_path})
    store = ctx.get(STORAGE_SERVICE)
    assert isinstance(store, SqliteStorageStore)

    await _seed_session_and_run(store)
    await scope.dispose()
    assert ctx.try_get(STORAGE_SERVICE) is None

    with sqlite3.connect(db_path) as raw:
        mode = raw.execute('PRAGMA journal_mode').fetchone()[0]
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert mode.lower() == 'wal'
    assert {
        'sessions',
        'runs',
        'events',
        'checkpoints',
        'tool_invocations',
        'leases',
        'memories',
    }.issubset(tables)


async def test_bindings_and_idempotency(tmp_path: Path) -> None:
    store = SqliteStorageStore(tmp_path / 'bindings.sqlite3')
    try:
        s1 = await store.create_or_get_session('s1', owner_id='alice', binding=_conv_binding('v1'))
        s1_again = await store.create_or_get_session('s1', owner_id='alice', binding=_conv_binding('v1'))
        assert s1.session_id == s1_again.session_id

        with pytest.raises(StorageAccessError):
            await store.create_or_get_session('s1', owner_id='bob', binding=_conv_binding('v1'))
        with pytest.raises(BindingMismatchError):
            await store.create_or_get_session('s1', owner_id='alice', binding=_conv_binding('v2'))

        with pytest.raises(BindingMismatchError):
            await store.create_or_get_run(
                'r-bad',
                session_id='s1',
                owner_id='alice',
                binding=_run_binding('v2'),
                idempotency_key='idem-bad',
                request_hash='h1',
            )

        r1 = await store.create_or_get_run(
            'r1',
            session_id='s1',
            owner_id='alice',
            binding=_run_binding('v1'),
            idempotency_key='idem-r1',
            request_hash='h1',
        )
        r1_dup = await store.create_or_get_run(
            'r1-other',
            session_id='s1',
            owner_id='alice',
            binding=_run_binding('v1'),
            idempotency_key='idem-r1',
            request_hash='h1',
        )
        assert r1_dup.run_id == r1.run_id

        with pytest.raises(IdempotencyConflictError):
            await store.create_or_get_run(
                'r1-conflict',
                session_id='s1',
                owner_id='alice',
                binding=_run_binding('v1'),
                idempotency_key='idem-r1',
                request_hash='different-hash',
            )

        cp = Checkpoint(
            run_id='r1',
            session_id='s1',
            version=1,
            sequence=0,
            binding=_run_binding('v1'),
            state={'step': 1},
        )
        await store.save_checkpoint(cp)
        loaded = await store.load_checkpoint('r1', expected_binding=_run_binding('v1'))
        assert loaded is not None and loaded.state == {'step': 1}
        status = await store.get_run_status('r1', owner_id='alice')
        assert status is not None and status.checkpoint_version == 1
        assert await store.get_run_status('r1', owner_id='bob') is None

        with pytest.raises(BindingMismatchError):
            await store.load_checkpoint('r1', expected_binding=_run_binding('v2'))
    finally:
        await store.close()


async def test_wal_concurrency_and_monotonic_sequences(tmp_path: Path) -> None:
    db_path = tmp_path / 'concurrent.sqlite3'
    store_a = SqliteStorageStore(db_path)
    store_b = SqliteStorageStore(db_path)
    try:
        await _seed_session_and_run(store_a)

        async def _writer(store: SqliteStorageStore, tag: str, count: int) -> list[int]:
            seqs: list[int] = []
            for idx in range(count):
                ev = await store.append_event(
                    'run-1',
                    session_id='sess-1',
                    kind='step.delta',
                    payload={'tag': tag, 'idx': idx},
                )
                seqs.append(ev.sequence)
            return seqs

        results = await asyncio.gather(
            _writer(store_a, 'a1', 15),
            _writer(store_a, 'a2', 15),
            _writer(store_b, 'b1', 15),
        )
        all_seqs = sorted(seq for batch in results for seq in batch)
        assert all_seqs == list(range(1, 46))

        dup_ev = await store_a.append_event(
            'run-1',
            session_id='sess-1',
            kind='step.delta',
            payload={'dup': True},
            event_id='fixed-ev-1',
        )
        dup_ev_retry = await store_b.append_event(
            'run-1',
            session_id='sess-1',
            kind='step.delta',
            payload={'dup': True},
            event_id='fixed-ev-1',
        )
        assert dup_ev_retry.sequence == dup_ev.sequence == 46
    finally:
        await store_a.close()
        await store_b.close()


async def test_gap_detection_and_snapshot_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / 'gaps.sqlite3'
    store = SqliteStorageStore(db_path)
    try:
        await _seed_session_and_run(store)
        for idx in range(1, 5):
            await store.append_event('run-1', session_id='sess-1', kind='ev', payload={'i': idx})

        page1 = await store.list_events('run-1', after_sequence=0, limit=2, owner_id='user-1')
        assert not page1.gap_detected and not page1.snapshot_required
        assert [e.sequence for e in page1.events] == [1, 2]
        assert page1.next_after_sequence == 2

        with pytest.raises(StorageAccessError):
            await store.list_events('run-1', after_sequence=0, owner_id='intruder')

        # Simulate a missing sequence in the durable log (seq 3 deleted).
        with sqlite3.connect(db_path) as raw:
            raw.execute("DELETE FROM events WHERE run_id = 'run-1' AND sequence = 3")
            raw.commit()

        # Without a checkpoint, snapshot falls back to RunStatus.
        gap_page = await store.list_events('run-1', after_sequence=0, limit=10)
        assert gap_page.gap_detected is True
        assert gap_page.snapshot_required is True
        assert [e.sequence for e in gap_page.events] == [1, 2]
        assert isinstance(gap_page.snapshot, RunStatus)
        assert gap_page.snapshot.latest_sequence == 4

        # With a checkpoint saved, snapshot returns the latest Checkpoint.
        cp = Checkpoint(
            run_id='run-1',
            session_id='sess-1',
            version=1,
            sequence=2,
            binding=_run_binding(),
            state={'cursor': 2},
        )
        await store.save_checkpoint(cp)
        gap_after_two = await store.list_events('run-1', after_sequence=2, limit=10)
        assert gap_after_two.gap_detected is True
        assert gap_after_two.snapshot_required is True
        assert gap_after_two.events == ()
        assert isinstance(gap_after_two.snapshot, Checkpoint)
        assert gap_after_two.snapshot.state == {'cursor': 2}

        # Cursor ahead of latest_sequence also triggers gap recovery.
        ahead = await store.list_events('run-1', after_sequence=99)
        assert ahead.gap_detected is True and ahead.snapshot_required is True
    finally:
        await store.close()


async def test_surface_op_projection_preserves_raw_log(tmp_path: Path) -> None:
    store = SqliteStorageStore(tmp_path / 'surface.sqlite3')
    try:
        await _seed_session_and_run(store)
        for idx in range(1, 5):
            await store.append_event('run-1', session_id='sess-1', kind='turn.msg', payload={'i': idx})
        await store.append_event(
            'run-1',
            session_id='sess-1',
            kind='compaction.summary',
            payload={'text': 'summary 1..3'},
            surface_op=SurfaceOp(op='replace', start_seq=1, end_seq=3, summary='summary 1..3'),
        )
        await store.append_event('run-1', session_id='sess-1', kind='turn.msg', payload={'i': 6})

        view = await store.project_surface('run-1')
        assert [e.sequence for e in view.events] == [4, 5, 6]
        assert len(view.replaced_ranges) == 1
        assert view.replaced_ranges[0].summary == 'summary 1..3'

        raw = await store.list_events('run-1', after_sequence=0, limit=20)
        assert [e.sequence for e in raw.events] == [1, 2, 3, 4, 5, 6]
    finally:
        await store.close()


async def test_tool_invocation_idempotency_quarantine_and_reconciliation(tmp_path: Path) -> None:
    store = SqliteStorageStore(tmp_path / 'tools.sqlite3')
    try:
        await _seed_session_and_run(store)

        rec = await store.claim_tool_invocation(
            'run-1',
            call_id='c1',
            tool_name='read_file',
            arguments_hash='arg-1',
        )
        assert rec.invocation_key == 'run-1:c1'
        assert rec.status == 'claimed'

        same = await store.claim_tool_invocation(
            'run-1',
            call_id='c1',
            tool_name='read_file',
            arguments_hash='arg-1',
        )
        assert same.status == 'claimed'

        with pytest.raises(IdempotencyConflictError):
            await store.claim_tool_invocation(
                'run-1',
                call_id='c1',
                tool_name='read_file',
                arguments_hash='arg-changed',
            )

        done = await store.complete_tool_invocation('run-1:c1', result=0, artifact_id='art-1')
        assert done.status == 'completed'
        assert done.result == 0
        assert done.artifact_id == 'art-1'

        # Uncertain failure quarantines invocation and run.
        await store.claim_tool_invocation(
            'run-1',
            call_id='c2',
            tool_name='http_post',
            arguments_hash='arg-2',
        )
        q_rec = await store.fail_tool_invocation('run-1:c2', error='network timeout', uncertain=True)
        assert q_rec.status == 'outcome_unknown'

        status = await store.get_run_status('run-1')
        assert status is not None and status.status == 'quarantined'

        # Inspecting the quarantined call returns outcome_unknown; new calls or un-reconciled transitions block.
        inspected = await store.claim_tool_invocation(
            'run-1',
            call_id='c2',
            tool_name='http_post',
            arguments_hash='arg-2',
        )
        assert inspected.status == 'outcome_unknown'

        with pytest.raises(QuarantinedInvocationError):
            await store.complete_tool_invocation('run-1:c2', result={'ok': True})
        with pytest.raises(QuarantinedInvocationError):
            await store.claim_tool_invocation(
                'run-1',
                call_id='c3',
                tool_name='echo',
                arguments_hash='arg-3',
            )
        with pytest.raises(QuarantinedInvocationError):
            await store.update_run_status('run-1', status='running')
        with pytest.raises(QuarantinedInvocationError):
            await store.update_run_status('run-1', status='cancelled', cancel_requested=True)

        # Cancel flag can still be persisted without masking quarantine.
        q_cancelled = await store.update_run_status('run-1', status='quarantined', cancel_requested=True)
        assert q_cancelled.status == 'quarantined' and q_cancelled.cancel_requested is True

        # Explicit reconciliation clears quarantine and permits recovery.
        reconciled = await store.reconcile_tool_invocation(
            'run-1:c2',
            resolution='completed',
            result={'confirmed': True},
            reconciled_by='operator-1',
        )
        assert reconciled.status == 'completed'
        assert reconciled.result == {'confirmed': True}

        recovered = await store.update_run_status('run-1', status='running')
        assert recovered.status == 'running'
    finally:
        await store.close()


async def test_lease_fencing_and_memory_isolation(tmp_path: Path) -> None:
    store = SqliteStorageStore(tmp_path / 'leases.sqlite3')
    try:
        await _seed_session_and_run(store)

        lease1 = await store.acquire_lease('run-1', owner_token='worker-a', ttl_seconds=60)
        assert lease1.fencing_token == 1

        with pytest.raises(LeaseConflictError):
            await store.acquire_lease('run-1', owner_token='worker-b', ttl_seconds=60)

        renewed = await store.heartbeat_lease(
            'run-1', owner_token='worker-a', fencing_token=lease1.fencing_token, ttl_seconds=0
        )
        assert renewed.fencing_token == 1

        # Expired lease can be taken over with a strictly higher fencing token.
        lease2 = await store.acquire_lease('run-1', owner_token='worker-b', ttl_seconds=60)
        assert lease2.fencing_token == 2

        with pytest.raises(StaleFenceError):
            await store.heartbeat_lease('run-1', owner_token='worker-a', fencing_token=1)
        with pytest.raises(StaleFenceError):
            await store.update_run_status('run-1', status='running', fencing_token=1)

        running = await store.update_run_status('run-1', status='running', fencing_token=2)
        assert running.status == 'running'

        # Owner-scoped memory isolation.
        await store.save_memory(
            MemoryEntry(
                memory_id='m1',
                owner_id='alice',
                namespace='prefs',
                key='editor',
                content='Prefers neovim with single quotes',
                tags=('ide', 'style'),
            )
        )
        assert len(await store.search_memory('alice', namespace='prefs', query='neovim', tags=('ide',))) == 1
        assert await store.search_memory('bob', namespace='prefs', query='neovim') == ()
        assert await store.delete_memory('m1', owner_id='bob') is False
        with pytest.raises(StorageAccessError):
            await store.save_memory(
                MemoryEntry(memory_id='m1', owner_id='bob', namespace='prefs', key='x', content='hijack')
            )
        assert await store.delete_memory('m1', owner_id='alice') is True
    finally:
        await store.close()


async def test_local_cas_artifacts_owner_and_utf8_range(tmp_path: Path) -> None:
    ctx = Context()
    art_root = tmp_path / '.harness' / 'artifacts'
    await ctx.plugin(LocalArtifactPlugin(), {'root_dir': art_root, 'max_read_bytes': 32})
    store = ctx.get(ARTIFACT_SERVICE)
    assert isinstance(store, LocalArtifactStore)

    sample = 'Hello 🌍世界🚀 — multi-byte UTF-8 boundary check!'
    ref_a = await store.put_text(sample, owner_id='alice')
    ref_b = await store.put_text(sample, owner_id='bob')
    assert ref_a.artifact_id == ref_a.sha256 == ref_b.artifact_id
    assert (art_root / 'blobs' / ref_a.sha256[:2] / ref_a.sha256).is_file()

    # Owner check isolation.
    secret_ref = await store.put_bytes(b'alice-secret', owner_id='alice')
    assert await store.get_ref(secret_ref.artifact_id, owner_id='alice') is not None
    assert await store.get_ref(secret_ref.artifact_id, owner_id='bob') is None
    with pytest.raises(ArtifactAccessError):
        await store.read_bytes(secret_ref.artifact_id, owner_id='bob')
    with pytest.raises(ArtifactAccessError):
        await store.read_text_range(secret_ref.artifact_id, offset=0, limit=10, owner_id='bob')
    with pytest.raises(ArtifactNotFoundError):
        await store.read_bytes('../escape', owner_id='alice')

    # Chunked UTF-8-safe reads reconstruct the exact original string.
    chunks: list[str] = []
    offset = 0
    while True:
        page = await store.read_text_range(ref_a.artifact_id, offset=offset, limit=7, owner_id='alice')
        chunks.append(page.text)
        if not page.has_more:
            assert page.next_offset == page.total_bytes
            break
        assert page.next_offset > offset
        offset = page.next_offset
    assert ''.join(chunks) == sample

    # Mid-codepoint offset aligns safely forward to the next UTF-8 character boundary.
    emoji_offset = len(b'Hello ') + 1
    aligned = await store.read_text_range(ref_a.artifact_id, offset=emoji_offset, limit=6, owner_id='alice')
    assert aligned.text.startswith('世界')

    # Tampered CAS blob fails closed on integrity check.
    blob_file = art_root / 'blobs' / secret_ref.sha256[:2] / secret_ref.sha256
    blob_file.write_bytes(b'tampered-bytes')
    with pytest.raises(ArtifactIntegrityError):
        await store.read_bytes(secret_ref.artifact_id, owner_id='alice')


async def test_list_sessions_and_list_quarantined_invocations_owner_scoped(tmp_path: Path) -> None:
    store = SqliteStorageStore(tmp_path / 'seam_list.sqlite3')
    try:
        await store.initialize()
        await store.create_or_get_session(
            'sess-a1',
            owner_id='alice',
            binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
        )
        await store.create_or_get_session(
            'sess-a2',
            owner_id='alice',
            binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
        )
        await store.create_or_get_session(
            'sess-b1',
            owner_id='bob',
            binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
        )

        alice_sessions = await store.list_sessions(owner_id='alice')
        assert {s.session_id for s in alice_sessions} == {'sess-a1', 'sess-a2'}
        assert len(await store.list_sessions('alice', limit=1)) == 1
        assert [s.session_id for s in await store.list_sessions(owner_id='bob')] == ['sess-b1']

        await store.create_or_get_run(
            'run-q1',
            session_id='sess-a1',
            owner_id='alice',
            binding=RunBinding(
                engine_type='harness.loop',
                engine_version='v1',
                engine_run_id='run-q1',
                engine_thread_id='sess-a1',
                tool_contract_version='t1',
                skill_snapshot_version='s1',
            ),
            idempotency_key='idem-q1',
            request_hash='hash-q1',
        )
        await store.claim_tool_invocation(
            'run-q1',
            call_id='call-ok',
            tool_name='echo',
            arguments_hash='h-ok',
        )
        await store.complete_tool_invocation('run-q1:call-ok', result='ok')
        await store.claim_tool_invocation(
            'run-q1',
            call_id='call-q',
            tool_name='http_post',
            arguments_hash='h-q',
        )
        await store.fail_tool_invocation('run-q1:call-q', error='timeout', uncertain=True)

        quarantined = await store.list_quarantined_invocations('run-q1', owner_id='alice')
        assert len(quarantined) == 1
        assert quarantined[0].invocation_key == 'run-q1:call-q'
        assert quarantined[0].status == 'outcome_unknown'

        with pytest.raises(StorageAccessError):
            await store.list_quarantined_invocations('run-q1', owner_id='bob')
        with pytest.raises(RunNotFoundError):
            await store.list_quarantined_invocations('run-missing', owner_id='alice')

        await store.reconcile_tool_invocation(
            'run-q1:call-q',
            resolution='failed',
            error='aborted',
            reconciled_by='alice',
        )
        assert await store.list_quarantined_invocations('run-q1', owner_id='alice') == ()
    finally:
        await store.close()
