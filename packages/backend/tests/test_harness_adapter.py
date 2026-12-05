from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from harness.config.registry import ConfigRegistryError
from harness.config.schema import PatchLayer, PluginEntry
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest, ApprovalResolution
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE, ExecutionPolicy
from harness.seams.model import MODEL_SERVICE, ModelRequest, ModelStreamChunk
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import (
    ChatMessage,
    Checkpoint,
    MemoryEntry,
    Principal,
    RunBinding,
)
from harness.seams.types import (
    ConversationEngineBinding as HarnessConversationEngineBinding,
)
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from weai.agent_runtime.artifacts import AgentArtifactStore
from weai.agent_runtime.contracts import (
    CURRENT_ENGINE_TYPE,
    CURRENT_ENGINE_VERSION,
    HARNESS_ENGINE_TYPE,
    HARNESS_ENGINE_VERSION,
    ConversationEngineBinding,
    resolve_engine_binding,
)
from weai.agent_runtime.harness_adapter.engine import WeAIHarnessEngine
from weai.agent_runtime.harness_adapter.plugins.document_plugin import WeAIDocumentPlugin
from weai.agent_runtime.harness_adapter.provider_plugin import WeAIProviderGatewayPlugin
from weai.agent_runtime.harness_adapter.storage.errors import (
    BindingMismatchError,
    IdempotencyConflictError,
    QuarantinedInvocationError,
    RunNotFoundError,
    StaleFenceError,
    StorageAccessError,
)
from weai.agent_runtime.harness_adapter.storage.plugin import WeAIPostgresStoragePlugin
from weai.agent_runtime.harness_adapter.storage.store import WeAIPostgresStorageStore
from weai.agent_runtime.models import AgentEvent, Base
from weai.agent_runtime.repository import AgentRepository
from weai.agent_runtime.runtime import AgentRuntime
from weai.integrations.google_workspace import GOOGLE_WORKSPACE_CLI_SERVICES
from weai.model_routing.provider_errors import ProviderPayloadTooLarge
from weai.utils.mcp.google_workspace_policy import issue_proposal


class _MemObjectStore:
    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}

    async def put(self, key: str, content: bytes, mime_type: str) -> None:
        self._data[key] = content

    async def get(self, key: str) -> bytes:
        return self._data[key]

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)


async def _make_repo(tmp_path) -> tuple[Any, AgentRepository]:
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "harness-adapter.db"}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, AgentRepository(async_sessionmaker(engine, expire_on_commit=False))


def test_opt_in_engine_selection_and_immutable_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('WEAI_AGENT_ENGINE', raising=False)
    default_binding = resolve_engine_binding()
    assert default_binding == ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION)

    monkeypatch.setenv('WEAI_AGENT_ENGINE', 'weai.harness')
    new_harness = resolve_engine_binding()
    assert new_harness == ConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)

    # Existing legacy conversation MUST stay on weai.agent_runtime:v1 even with WEAI_AGENT_ENGINE=weai.harness.
    legacy_pinned = resolve_engine_binding(
        existing_binding=ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION)
    )
    assert legacy_pinned == ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION)

    # Existing harness conversation stays on weai.harness:v1 even when env rolls back.
    monkeypatch.delenv('WEAI_AGENT_ENGINE', raising=False)
    harness_pinned = resolve_engine_binding(
        existing_binding=ConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)
    )
    assert harness_pinned == ConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)

    with pytest.raises(HTTPException) as exc:
        resolve_engine_binding(
            existing_binding=ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
            engine_type=HARNESS_ENGINE_TYPE,
            strict_existing=True,
        )
    assert exc.value.status_code == 409
    assert exc.value.detail['code'] == 'runtime_binding_mismatch'


@pytest.mark.asyncio
async def test_configured_engine_and_cross_engine_checkpoint_resume_rejected(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    try:
        monkeypatch.delenv('WEAI_AGENT_ENGINE', raising=False)
        default_rt = AgentRuntime.configured_engine(repository=repo)
        assert isinstance(default_rt, AgentRuntime)
        assert default_rt.engine_binding == ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION)

        harness_rt = AgentRuntime.configured_engine(engine_type=HARNESS_ENGINE_TYPE, repository=repo)
        assert isinstance(harness_rt, WeAIHarnessEngine)
        assert harness_rt.engine_binding == ConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)

        # Legacy conversation + checkpoint cannot be resumed on WeAIHarnessEngine.
        legacy_session = await repo.create_session(
            'user-1',
            'chat-legacy',
            engine_binding=ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
        )
        legacy_turn = await repo.create_turn(
            legacy_session.id,
            {'messages': []},
            chat_message_id='msg-1',
            user_message_id='umsg-1',
        )
        await repo.claim_turn_by_id(legacy_turn.id, 'worker-1')
        await repo.save_checkpoint(
            legacy_turn.id,
            {
                'run_binding': {
                    'engine_type': CURRENT_ENGINE_TYPE,
                    'engine_version': CURRENT_ENGINE_VERSION,
                    'engine_run_id': legacy_turn.id,
                    'engine_thread_id': legacy_session.id,
                }
            },
            kind='turn',
            run_attempt=1,
        )
        await repo.set_turn_status(legacy_turn.id, 'paused', run_attempt=1, event_type='turn.paused')

        # Existing legacy session stays on AgentRuntime even when WEAI_AGENT_ENGINE=weai.harness.
        monkeypatch.setenv('WEAI_AGENT_ENGINE', 'weai.harness')
        selected = AgentRuntime.configured_engine(session=legacy_session, repository=repo)
        assert isinstance(selected, AgentRuntime)

        async with harness_rt:
            with pytest.raises(HTTPException) as cross_start:
                await harness_rt.start(
                    owner_id='user-1',
                    chat_id='chat-legacy',
                    model_id='gpt-4',
                    messages=[{'role': 'user', 'content': 'hi'}],
                )
            assert cross_start.value.status_code == 409
            assert cross_start.value.detail['code'] == 'runtime_binding_mismatch'

            with pytest.raises(HTTPException) as cross_resume:
                await harness_rt.resume(legacy_turn.id, owner_id='user-1')
            assert cross_resume.value.status_code == 409
            assert cross_resume.value.detail['code'] == 'runtime_binding_mismatch'

        # Harness conversation cannot be resumed on legacy AgentRuntime.
        harness_session = await repo.create_session(
            'user-2',
            'chat-harness',
            engine_binding=ConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
        )
        harness_turn = await repo.create_turn(
            harness_session.id,
            {'messages': []},
            chat_message_id='msg-2',
            user_message_id='umsg-2',
        )
        await repo.claim_turn_by_id(harness_turn.id, 'worker-2')
        await repo.set_turn_status(harness_turn.id, 'paused', run_attempt=1, event_type='turn.paused')

        async def _noop() -> dict:
            return {'ok': True}

        with pytest.raises(HTTPException) as reverse_resume:
            await default_rt.resume(harness_turn.id, owner_id='user-2', handler=_noop)
        assert reverse_resume.value.status_code == 409
        assert reverse_resume.value.detail['code'] == 'runtime_binding_mismatch'
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_enterprise_profile_forbids_code_plugins_and_end_to_end_turn_persists_and_emits(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    try:
        with pytest.raises(ConfigRegistryError, match='allow_code_plugins'):
            WeAIHarnessEngine(
                repository=repo,
                runtime_overlay=PatchLayer(layer='runtime_overlay', allow_code_plugins=True),
            )

        with pytest.raises(ConfigRegistryError, match='allow_code_plugins'):
            bad_engine = WeAIHarnessEngine(
                repository=repo,
                extra_plugins={'code.custom': (lambda: WeAIDocumentPlugin())},
                runtime_overlay=PatchLayer(
                    layer='runtime_overlay',
                    plugins=[PluginEntry(entry_id='bad_code', plugin='code.custom')],
                ),
            )
            bad_engine.registry.register('code.custom', lambda: WeAIDocumentPlugin(), is_code_plugin=True)
            await bad_engine.ensure_started()

        emitted: list[dict[str, Any]] = []

        async def _emitter(payload: dict[str, Any]) -> None:
            emitted.append(payload)

        async def _fake_stream(prepared: Any, req: ModelRequest):
            yield ModelStreamChunk(delta_text='Hello from WeAI Harness!')
            yield ModelStreamChunk(finish_reason='stop')

        art_store = AgentArtifactStore(repo, _MemObjectStore())
        engine = WeAIHarnessEngine(
            repository=repo,
            artifact_store=art_store,
            provider_config={'stream_fn': _fake_stream},
            transport_config={'emitter': _emitter},
        )
        async with engine:
            assert engine.resolved_config.allow_code_plugins is False
            contexts = await engine.compose_contexts(
                user={'id': 'owner-1', 'role': 'admin', 'group_ids': ['grp-1']},
                session_id='sess-ctx',
                run_id='run-ctx',
            )
            assert contexts.app.scope_level == 'app'
            assert contexts.user.principal.user_id == 'owner-1'
            assert contexts.user.principal.roles == ('admin',)
            assert contexts.session.session_id == 'sess-ctx'
            assert contexts.run.run_id == 'run-ctx'
            await contexts.dispose()

            started = await engine.start(
                owner_id='owner-1',
                chat_id='chat-e2e',
                chat_message_id='msg-e2e',
                model_id='gpt-4',
                messages=[{'role': 'user', 'content': 'Say hi'}],
            )
            final = await engine.wait_for_run(started['turn_id'], owner_id='owner-1')
            assert final['status'] == 'completed'
            assert final['conversation_binding'] == {'engine_type': 'weai.harness', 'engine_version': 'v1'}

            replay = await engine.stream(started['turn_id'], owner_id='owner-1', after_sequence=0)
            assert len(replay['events']) >= 3
            assert replay['gap_detected'] is False
            assert replay['snapshot_required'] is False

            # Socket.IO events were only emitted after DB persistence and carry runtime_* metadata.
            assert len(emitted) == len(replay['events'])
            seqs = [item['runtime_event_sequence'] for item in emitted]
            assert seqs == sorted(seqs)
            assert all(item['runtime_turn_id'] == started['turn_id'] for item in emitted)
            assert all(item['runtime_event_id'] for item in emitted)
            db_events = await repo.list_events(started['turn_id'])
            assert all(ev.published_at is not None for ev in db_events)
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_storage_plugin_leases_gaps_quarantine_and_artifacts(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    try:
        art_store = AgentArtifactStore(repo, _MemObjectStore())
        plugin = WeAIPostgresStoragePlugin(repo, artifact_store=art_store)
        harness = WeAIHarnessEngine(repository=repo, artifact_store=art_store)
        async with harness:
            store = harness.app.ctx.get(STORAGE_SERVICE)
            assert plugin.name == 'weai-postgres-storage'
            conv_binding = HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)
            run_binding = RunBinding(
                engine_type=HARNESS_ENGINE_TYPE,
                engine_version=HARNESS_ENGINE_VERSION,
                engine_run_id='run-1',
                engine_thread_id='sess-1',
                tool_contract_version='tools-v1',
                skill_snapshot_version='skills-v1',
            )
            await store.create_or_get_session('sess-1', owner_id='u1', binding=conv_binding)
            with pytest.raises(BindingMismatchError):
                await store.create_or_get_session(
                    'sess-1',
                    owner_id='u1',
                    binding=HarnessConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION),
                )

            run = await store.create_or_get_run(
                'run-1',
                session_id='sess-1',
                owner_id='u1',
                binding=run_binding,
                idempotency_key='idem-1',
                request_hash='hash-1',
            )
            assert run.status == 'queued'
            with pytest.raises(IdempotencyConflictError):
                await store.create_or_get_run(
                    'run-1',
                    session_id='sess-1',
                    owner_id='u1',
                    binding=run_binding,
                    idempotency_key='idem-1',
                    request_hash='hash-different',
                )

            lease1 = await store.acquire_lease('run-1', owner_token='w1', ttl_seconds=60)
            lease2 = await store.heartbeat_lease('run-1', owner_token='w1', fencing_token=lease1.fencing_token)
            assert lease2.fencing_token == lease1.fencing_token
            with pytest.raises(StaleFenceError):
                await store.heartbeat_lease('run-1', owner_token='w1', fencing_token=lease1.fencing_token + 99)

            ev1 = await store.append_event(
                'run-1', session_id='sess-1', kind='assistant/text_delta', payload={'delta': 'A'}
            )
            ev2 = await store.append_event(
                'run-1', session_id='sess-1', kind='assistant/text_delta', payload={'delta': 'B'}
            )
            ev3 = await store.append_event(
                'run-1', session_id='sess-1', kind='assistant/text_delta', payload={'delta': 'C'}
            )
            assert (ev1.sequence, ev2.sequence, ev3.sequence) == (1, 2, 3)

            cp = Checkpoint(
                run_id='run-1',
                session_id='sess-1',
                version=1,
                sequence=3,
                binding=run_binding,
                state={'step': 1},
            )
            await store.save_checkpoint(cp)
            loaded = await store.load_checkpoint('run-1', expected_binding=run_binding)
            assert loaded is not None and loaded.state['step'] == 1
            with pytest.raises(HTTPException) as bad_cp:
                await store.load_checkpoint(
                    'run-1',
                    expected_binding=RunBinding(
                        engine_type=CURRENT_ENGINE_TYPE,
                        engine_version=CURRENT_ENGINE_VERSION,
                        engine_run_id='run-1',
                        engine_thread_id='sess-1',
                        tool_contract_version='tools-v1',
                        skill_snapshot_version='skills-v1',
                    ),
                )
            assert bad_cp.value.status_code == 409
            assert bad_cp.value.detail['code'] == 'runtime_binding_mismatch'

            # Gap detection returns snapshot_required=True + Checkpoint snapshot.
            async with repo._session_factory() as db:
                await db.execute(delete(AgentEvent).where(AgentEvent.turn_id == 'run-1', AgentEvent.sequence == 2))
                await db.commit()
            page = await store.list_events('run-1', after_sequence=0, owner_id='u1')
            assert page.gap_detected is True
            assert page.snapshot_required is True
            assert isinstance(page.snapshot, Checkpoint)

            # Quarantine blocks new tool claims and status transitions until reconciled.
            inv = await store.claim_tool_invocation(
                'run-1', call_id='c1', tool_name='send_mail', arguments_hash='ah1'
            )
            await store.fail_tool_invocation(inv.invocation_key, error='timeout', uncertain=True)
            status = await store.get_run_status('run-1', owner_id='u1')
            assert status is not None and status.status == 'quarantined'
            with pytest.raises(QuarantinedInvocationError):
                await store.claim_tool_invocation('run-1', call_id='c2', tool_name='read_doc', arguments_hash='ah2')

            await store.reconcile_tool_invocation(
                inv.invocation_key, resolution='completed', result='sent', reconciled_by='admin-1'
            )
            status_after = await store.get_run_status('run-1', owner_id='u1')
            assert status_after is not None and status_after.status == 'recovering'

            # Artifact adapter check.
            art_svc = harness.app.ctx.get(ARTIFACT_SERVICE)
            ref = await art_svc.put_text('hello world', owner_id='u1')
            text_slice = await art_svc.read_text_range(ref.artifact_id, offset=0, limit=5, owner_id='u1')
            assert text_slice.text == 'hello'
            assert text_slice.has_more is True
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_provider_gateway_plugin_enforces_budgets_and_zero_ollama(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    called = []

    async def _stream_fn(prepared: Any, req: ModelRequest):
        called.append(prepared)
        yield ModelStreamChunk(delta_text='ok')

    try:
        with pytest.raises(ValueError, match='Ollama'):
            WeAIProviderGatewayPlugin({'base_url': 'http://127.0.0.1:11434/v1'})

        engine = WeAIHarnessEngine(
            repository=repo,
            provider_config={'stream_fn': _stream_fn},
        )
        async with engine:
            model_svc = engine.app.ctx.get(MODEL_SERVICE)
            with pytest.raises(ValueError, match='Ollama'):
                model_svc.serialize_request(
                    ModelRequest(model='ollama/llama3', messages=(ChatMessage(role='user', content='hi'),))
                )

            # Single oversized user message (> 95,000 prep / 100,000 wire) must fail BEFORE stream_fn.
            oversized = ModelRequest(
                model='gpt-4',
                messages=(ChatMessage(role='user', content='x' * 96_000),),
            )
            with pytest.raises(ProviderPayloadTooLarge):
                async for _ in model_svc.stream(oversized):
                    pass
            assert called == []

            # Multiple turns exceeding 95,000 chars compact older complete turns and succeed.
            compactable = ModelRequest(
                model='gpt-4',
                messages=(
                    ChatMessage(role='system', content='Keep instructions.'),
                    ChatMessage(role='user', content='old turn ' * 6000),
                    ChatMessage(role='assistant', content='old reply ' * 6000),
                    ChatMessage(role='user', content='latest question'),
                ),
            )
            chunks = [chunk async for chunk in model_svc.stream(compactable)]
            assert chunks[0].delta_text == 'ok'
            assert len(called) == 1
            assert len(called[0].wire_body) <= 95_000
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_document_plugin_never_exposes_commit_or_rollback_tools(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    try:
        called_args: list[dict[str, Any]] = []

        async def _fake_list(**kwargs: Any) -> list[dict[str, Any]]:
            called_args.append(kwargs)
            return [{'id': 'doc-1', 'filename': 'spec.docx', 'revision': 2}]

        engine = WeAIHarnessEngine(
            repository=repo,
            document_handlers={'list_editable_documents': _fake_list},
        )
        async with engine:
            storage = engine.app.ctx.get(STORAGE_SERVICE)
            await storage.create_or_get_session(
                's1',
                owner_id='u1',
                binding=HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
            )
            await storage.create_or_get_run(
                'r1',
                session_id='s1',
                owner_id='u1',
                binding=RunBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION, 'r1', 's1', 't1', 's1'),
                idempotency_key='idem-doc-1',
                request_hash='rh-doc-1',
            )

            tool_svc = engine.app.ctx.get(TOOL_SERVICE)
            names = {defn.name for defn in tool_svc.list_schemas()}
            assert {
                'list_editable_documents',
                'inspect_document',
                'read_editable_document',
                'search_editable_document',
                'propose_document_edit',
                'export_document',
            }.issubset(names)
            forbidden = {'commit_preview', 'commit_document', 'rollback_document', 'approve_preview', 'reject_preview'}
            assert names.isdisjoint(forbidden)

            exec_ctx = ToolExecutionContext(
                run_id='r1',
                session_id='s1',
                call_id='c1',
                principal=Principal(user_id='u1', roles=('user',)),
                metadata={'chat_id': 'chat-1', 'resource_scope_ids': ['doc-1']},
            )
            res = await tool_svc.invoke('list_editable_documents', {}, exec_ctx)
            assert res.is_error is False
            assert 'spec.docx' in str(res.content)
            assert called_args[0]['__user__']['id'] == 'u1'
            assert called_args[0]['__chat_id__'] == 'chat-1'

            # ApprovalService also refuses RevisionService actions fail-closed.
            approval_svc = engine.app.ctx.get(APPROVAL_SERVICE)
            decision = await approval_svc.evaluate(
                ApprovalRequest(
                    request_id='req-1',
                    run_id='r1',
                    session_id='s1',
                    owner_id='u1',
                    action='commit_preview',
                    tool_name='commit_preview',
                )
            )
            assert decision.decision == 'deny'
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_sandbox_google_workspace_and_approval_plugins(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    recorded_sandbox_requests: list[tuple[str, dict[str, Any], str]] = []

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        recorded_sandbox_requests.append(
            (request.url.path, body, request.headers.get('X-Agent-Runtime-Sandbox-Token', ''))
        )
        if request.url.path == '/fs/read':
            return httpx.Response(200, json={'content': 'sandbox-file-text'})
        return httpx.Response(200, json={'exit_code': 0, 'stdout': 'ok', 'stderr': ''})

    mock_client = httpx.AsyncClient(
        base_url='http://sandbox.local:8765',
        transport=httpx.MockTransport(_mock_transport),
    )
    monkeypatch.setenv('WEAI_SECRET_KEY', 'test-signing-secret-key-123456')

    paused_calls: list[str] = []

    async def _fake_pause(chat_id: str, msg_id: str, output: list, form: dict, meta: dict) -> None:
        paused_calls.append(msg_id)

    async def _fake_gws_auth(user_id: str, cli: str) -> dict[str, str]:
        return {'user_id': user_id, 'cli': cli}

    async def _fake_gws_exec(cli: str, ns: str, cmd: str, args: Any, timeout: int, ctx: ToolExecutionContext) -> dict:
        return {'cli': cli, 'namespace': ns, 'command': cmd, 'exit_code': 0}

    try:
        engine = WeAIHarnessEngine(
            repository=repo,
            enable_sandbox=True,
            sandbox_config={
                'base_url': 'http://sandbox.local:8765',
                'token': 'sbx-secret-token',
                'workspace_id': 'ws-1',
                'mode': 'workspace-write',
                'http_client': mock_client,
            },
            enable_google_workspace=True,
            google_workspace_config={
                'services': ('gdrive', 'gmail'),
                'require_signed_proposal': True,
                'authorizer': _fake_gws_auth,
                'executor': _fake_gws_exec,
            },
            approval_config={'fail_closed': True, 'pause_fn': _fake_pause},
        )
        async with engine:
            # Sandbox check
            fs = engine.app.ctx.get(FILESYSTEM_SERVICE)
            shell = engine.app.ctx.get(SHELL_SERVICE)
            text = await fs.read('work/notes.txt')
            assert text == 'sandbox-file-text'
            shell_res = await shell.exec('echo ok', policy=ExecutionPolicy(mode='workspace-write'))
            assert shell_res.exit_code == 0
            assert recorded_sandbox_requests[0][2] == 'sbx-secret-token'

            storage = engine.app.ctx.get(STORAGE_SERVICE)
            await storage.create_or_get_session(
                'sess-g1',
                owner_id='u1',
                binding=HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION),
            )
            await storage.create_or_get_run(
                'run-g1',
                session_id='sess-g1',
                owner_id='u1',
                binding=RunBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION, 'run-g1', 'sess-g1', 't1', 's1'),
                idempotency_key='idem-g1',
                request_hash='rh-g1',
            )

            # Google Workspace RBAC + signed proposal verification
            tool_svc = engine.app.ctx.get(TOOL_SERVICE)
            ro_ctx = ToolExecutionContext(
                run_id='run-g1',
                session_id='sess-g1',
                call_id='call-ro',
                principal=Principal(user_id='u1'),
                metadata={'chat_id': 'chat-g1'},
            )
            ro_res = await tool_svc.invoke('gdrive_readonly', {'command': 'ls'}, ro_ctx)
            assert ro_res.is_error is False
            assert 'gdrive' in str(ro_res.content)

            # Mutating tool with pre-approval but missing signed proposal -> HTTP 403 error
            bad_mut_ctx = ToolExecutionContext(
                run_id='run-g1',
                session_id='sess-g1',
                call_id='call-mut-bad',
                principal=Principal(user_id='u1'),
                metadata={'chat_id': 'chat-g1', 'approval_resolution': True},
            )
            bad_mut_res = await tool_svc.invoke('gmail_mutate', {'command': 'create-draft'}, bad_mut_ctx)
            assert bad_mut_res.is_error is True
            assert 'signed proposal' in str(bad_mut_res.content)

            # Valid signed proposal succeeds when approved
            args = {'command': 'create-draft'}
            target = {'url': GOOGLE_WORKSPACE_CLI_SERVICES['gmail']['target_url']}
            proposal = issue_proposal(
                'u1',
                'chat-g1',
                'run-g1',
                {
                    'call_id': 'call-mut-ok',
                    'name': 'gmail_mutate',
                    'arguments': args,
                    'workspace_target': target,
                },
            )
            good_mut_ctx = ToolExecutionContext(
                run_id='run-g1',
                session_id='sess-g1',
                call_id='call-mut-ok',
                principal=Principal(user_id='u1'),
                metadata={
                    'chat_id': 'chat-g1',
                    'message_id': 'run-g1',
                    'workspace_target': target,
                    'workspace_proposal': proposal,
                    'approval_resolution': ApprovalResolution(
                        request_id='run-g1:call-mut-ok', approved=True, approver_id='u1'
                    ),
                },
            )
            good_mut_res = await tool_svc.invoke('gmail_mutate', args, good_mut_ctx)
            assert good_mut_res.is_error is False
            assert 'create-draft' in str(good_mut_res.content)

            # Approval bridge pause_for_tool_approval check
            approval_svc = engine.app.ctx.get(APPROVAL_SERVICE)
            with pytest.raises(Exception) as pause_exc:
                await approval_svc.request_approval(
                    ApprovalRequest(
                        request_id='run-g1:call-pause',
                        run_id='run-g1',
                        session_id='sess-g1',
                        owner_id='u1',
                        action='gmail_mutate',
                        tool_name='gmail_mutate',
                        arguments={'command': 'create-draft'},
                    )
                )
            assert getattr(pause_exc.value, 'pause_state', None) == 'waiting_approval'
            assert paused_calls == ['run-g1']
    finally:
        await mock_client.aclose()
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_storage_memory_persists_across_store_reconstruction(tmp_path) -> None:
    db_engine, repo_a = await _make_repo(tmp_path)
    try:
        store_a = WeAIPostgresStorageStore(repo_a)

        saved = await store_a.save_memory(
            MemoryEntry(
                memory_id='mem-1',
                owner_id='user-a',
                namespace='prefs',
                key='output_format',
                content='Always cite section numbers for financial tables.',
                tags=('finance', 'citations'),
                metadata={'source': 'user_instruction'},
            )
        )
        assert saved.memory_id == 'mem-1'
        assert saved.tags == ('finance', 'citations')

        # Cross-owner overwrite with the same memory_id must be denied
        with pytest.raises(StorageAccessError):
            await store_a.save_memory(
                MemoryEntry(
                    memory_id='mem-1',
                    owner_id='user-b',
                    namespace='prefs',
                    key='output_format',
                    content='hijack',
                )
            )

        # Reconstruct a fresh store instance (simulating process restart / new worker)
        repo_b = AgentRepository(repo_a._session_factory)
        store_b = WeAIPostgresStorageStore(repo_b)

        found = await store_b.search_memory(
            'user-a',
            namespace='prefs',
            query='financial',
            tags=('citations',),
        )
        assert len(found) == 1
        assert found[0].memory_id == 'mem-1'
        assert found[0].key == 'output_format'
        assert found[0].metadata == {'source': 'user_instruction'}

        # Cross-owner search and delete isolation
        assert await store_b.search_memory('user-b', namespace='prefs') == ()
        assert await store_b.delete_memory('mem-1', owner_id='user-b') is False
        assert await store_b.delete_memory('mem-1', owner_id='user-a') is True
        assert await store_b.search_memory('user-a', namespace='prefs') == ()
    finally:
        await db_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_storage_list_sessions_and_quarantined_invocations(tmp_path) -> None:
    db_engine, repo = await _make_repo(tmp_path)
    try:
        store = WeAIPostgresStorageStore(repo)
        binding = HarnessConversationEngineBinding(HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION)
        await store.create_or_get_session('sess-u1-a', owner_id='u1', binding=binding)
        await store.create_or_get_session('sess-u1-b', owner_id='u1', binding=binding)
        await store.create_or_get_session('sess-u2-a', owner_id='u2', binding=binding)

        u1_sessions = await store.list_sessions('u1', limit=10)
        assert {s.session_id for s in u1_sessions} == {'sess-u1-a', 'sess-u1-b'}
        assert len(await store.list_sessions('u1', limit=1)) == 1
        assert [s.session_id for s in await store.list_sessions('u2')] == ['sess-u2-a']

        run_binding = RunBinding(
            HARNESS_ENGINE_TYPE,
            HARNESS_ENGINE_VERSION,
            'run-q1',
            'sess-u1-a',
            'tools-v1',
            'skills-v1',
        )
        await store.create_or_get_run(
            'run-q1',
            session_id='sess-u1-a',
            owner_id='u1',
            binding=run_binding,
            idempotency_key='idem-q1',
            request_hash='rh-q1',
        )
        inv = await store.claim_tool_invocation(
            'run-q1',
            call_id='call-q1',
            tool_name='external_write',
            arguments_hash='args-q1',
        )
        await store.fail_tool_invocation(inv.invocation_key, error='timeout', uncertain=True)

        quarantined = await store.list_quarantined_invocations('run-q1', owner_id='u1')
        assert len(quarantined) == 1
        assert quarantined[0].invocation_key == 'run-q1:call-q1'
        assert quarantined[0].status == 'outcome_unknown'

        with pytest.raises(StorageAccessError):
            await store.list_quarantined_invocations('run-q1', owner_id='u2')
        with pytest.raises(RunNotFoundError):
            await store.list_quarantined_invocations('missing-run', owner_id='u1')

        await store.reconcile_tool_invocation(
            inv.invocation_key,
            resolution='completed',
            result={'ok': True},
            reconciled_by='u1',
        )
        assert await store.list_quarantined_invocations('run-q1', owner_id='u1') == ()
    finally:
        await db_engine.dispose()
