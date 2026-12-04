"""Tests for PlanModePlugin state machine, tool/guard write gating, approvals, and events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest

from harness.kernel import Context
from harness.plugins.agent_loop.plugin import AgentLoopPlugin
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.models import count_content_tokens, deterministic_dumps
from harness.plugins.plan_mode import PlanModeConfig, PlanModePlugin
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.tool_guard.config import ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, StartRunRequest
from harness.seams.approval import ApprovalResolution
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.plan import PLAN_SERVICE, PlanStep
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import ChatMessage, ConversationEngineBinding, Principal, RunBinding, ToolCallBlock


class _ScriptedModel(ModelService):
    def __init__(self, scripts: list[list[ModelStreamChunk]]) -> None:
        self._scripts = list(scripts)
        self.requests: list[ModelRequest] = []

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        body = deterministic_dumps(
            {
                'model': request.model,
                'messages': [{'role': m.role, 'content': str(m.content)} for m in request.messages],
                'tools': list(request.tools),
            }
        )
        return SerializedRequest(
            body_json=body,
            char_count=len(body),
            byte_count=len(body.encode('utf-8')),
            estimated_tokens=count_content_tokens(body, model=request.model),
        )

    def count_tokens(self, content: str | Sequence[ChatMessage], *, model: str | None = None) -> int:
        return count_content_tokens(content, model=model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        self.requests.append(request)
        script = self._scripts.pop(0) if self._scripts else [ModelStreamChunk(delta_text='done', finish_reason='stop')]
        for chunk in script:
            await asyncio.sleep(0)
            yield chunk


def _exec_ctx(
    run_id: str = 'run-1',
    session_id: str = 'sess-1',
    user_id: str = 'user-1',
    call_id: str = 'c1',
) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id=run_id,
        session_id=session_id,
        call_id=call_id,
        principal=Principal(user_id=user_id),
    )


async def _seed_run(app_ctx: Context, *, run_id: str, session_id: str, owner_id: str) -> None:
    storage = app_ctx.get(STORAGE_SERVICE)
    await storage.create_or_get_session(
        session_id,
        owner_id=owner_id,
        binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
    )
    await storage.create_or_get_run(
        run_id,
        session_id=session_id,
        owner_id=owner_id,
        binding=RunBinding(
            engine_type='harness.loop',
            engine_version='v1',
            engine_run_id=run_id,
            engine_thread_id=session_id,
            tool_contract_version='v1',
            skill_snapshot_version='v1',
        ),
        idempotency_key=f'idem:{run_id}',
        request_hash=f'hash:{run_id}',
    )


async def test_plan_mode_blocks_mutations_allows_plan_files_and_requires_approval_on_exit(
    app_ctx: Context, tmp_path: Any
) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(
        ToolGuardLedgerPlugin(),
        ToolGuardConfig(
            mode='ask',
            approval_handler=lambda req: ApprovalResolution(
                request_id=req.request_id,
                approved=req.tool_name == 'exit_plan_mode',
                approver_id='reviewer-1',
                reason='Plan looks good',
            ),
        ),
    )
    await app_ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await app_ctx.plugin(PlanModePlugin(), {'default_phase': 'plan'})
    await _seed_run(app_ctx, run_id='run-1', session_id='sess-1', owner_id='user-1')

    tools = app_ctx.get(TOOL_SERVICE)
    plan_service = app_ctx.get(PLAN_SERVICE)
    prompt_service = app_ctx.get(PROMPT_SERVICE)

    assert any(sec.section_id == 'plan_mode_guidance' for sec in prompt_service.list_sections())

    written: list[tuple[str, str]] = []

    async def _write_file(args: Mapping[str, Any], _ctx: ToolExecutionContext) -> str:
        written.append((str(args['path']), str(args['content'])))
        return f"wrote:{args['path']}"

    tools.register(
        ToolDefinition(name='read_file', description='Read', read_only=True, idempotent=True),
        lambda args, _ctx: asyncio.sleep(0, result=f"read:{args['path']}"),
    )
    tools.register(
        ToolDefinition(name='write_file', description='Write', read_only=False, idempotent=True),
        _write_file,
    )

    plan_events: list[dict[str, Any]] = []
    app_ctx.events.on('plan.updated', lambda ev: plan_events.append(dict(ev)))

    # Read-only tool allowed in plan mode
    ro_res = await tools.invoke('read_file', {'path': 'src/app.py'}, _exec_ctx(call_id='c-ro'))
    assert not ro_res.is_error
    assert ro_res.content == 'read:src/app.py'

    # Mutating workspace write blocked in plan mode at -100 priority
    blocked = await tools.invoke('write_file', {'path': 'src/app.py', 'content': 'bad'}, _exec_ctx(call_id='c-block'))
    assert blocked.is_error
    assert 'blocked' in str(blocked.content).lower()
    assert 'plan mode' in str(blocked.content).lower()
    assert written == []

    # Explicit plan-file write allowed in plan mode
    plan_file_res = await tools.invoke(
        'write_file',
        {'path': '.harness/plans/feature.md', 'content': '# Plan'},
        _exec_ctx(call_id='c-planfile'),
    )
    assert not plan_file_res.is_error
    assert written == [('.harness/plans/feature.md', '# Plan')]

    # update_plan allowed in plan mode and emits plan.updated
    upd_res = await tools.invoke(
        'update_plan',
        {'steps': [{'step_id': 's1', 'title': 'Inspect code', 'status': 'in_progress'}]},
        _exec_ctx(call_id='c-upd'),
    )
    assert not upd_res.is_error
    assert plan_events[-1]['phase'] == 'plan'
    assert plan_events[-1]['steps'][0]['title'] == 'Inspect code'

    # exit_plan_mode invokes approval handler, transitions to execute, and unblocks write_file
    exit_res = await tools.invoke('exit_plan_mode', {'summary': 'Ready'}, _exec_ctx(call_id='c-exit'))
    assert not exit_res.is_error
    parsed = json.loads(str(exit_res.content))
    assert parsed['phase'] == 'execute'
    assert parsed['approved'] is True
    assert await plan_service.is_tool_allowed('run-1', tool_name='write_file', read_only=False)

    # Now review phase blocks mutations again when review_blocks_mutations=True
    await plan_service.set_phase('run-1', owner_id='user-1', phase='review')
    assert not await plan_service.is_tool_allowed('run-1', tool_name='write_file', read_only=False)
    assert await plan_service.is_tool_allowed('run-1', tool_name='read_file', read_only=True)


async def test_plan_mode_owner_isolation_and_review_config(app_ctx: Context) -> None:
    await app_ctx.plugin(PlanModePlugin(), PlanModeConfig(default_phase='plan', review_blocks_mutations=False))
    plan_service = app_ctx.get(PLAN_SERVICE)

    await plan_service.update_steps(
        'run-own',
        owner_id='owner-a',
        steps=[PlanStep(step_id='1', title='Step one')],
    )
    with pytest.raises(PermissionError):
        await plan_service.get_plan('run-own', owner_id='owner-b')
    with pytest.raises(PermissionError):
        await plan_service.set_phase('run-own', owner_id='owner-b', phase='execute')
    with pytest.raises(PermissionError):
        await plan_service.update_steps('run-own', owner_id='owner-b', steps=[])

    await plan_service.set_phase('run-own', owner_id='owner-a', phase='review')
    assert await plan_service.is_tool_allowed('run-own', tool_name='write_file', read_only=False)


async def test_plan_mode_end_to_end_pause_resume_and_durable_events(app_ctx: Context, tmp_path: Any) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    await app_ctx.plugin(LocalArtifactPlugin(), {'root_dir': str(tmp_path / 'artifacts')})
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))
    await app_ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await app_ctx.plugin(PlanModePlugin(), {'default_phase': 'execute'})

    written: list[str] = []
    tools = app_ctx.get(TOOL_SERVICE)
    tools.register(
        ToolDefinition(name='write_file', description='Write', read_only=False, idempotent=True),
        lambda args, _ctx: asyncio.sleep(0, result=written.append(str(args['path'])) or 'ok'),
    )

    model = _ScriptedModel(
        [
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='c1', name='enter_plan_mode', arguments={'reason': 'Design'})
                )
            ],
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c2', name='write_file', arguments={'path': 'a.py', 'content': 'x'}
                    )
                )
            ],
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(call_id='c3', name='exit_plan_mode', arguments={'summary': 'Go'})
                )
            ],
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c4', name='write_file', arguments={'path': 'a.py', 'content': 'x'}
                    )
                )
            ],
            [
                ModelStreamChunk(
                    delta_text='Completed after approval', finish_reason='stop', usage=ModelUsage(10, 5, 15)
                )
            ],
        ]
    )
    app_ctx.provide(MODEL_SERVICE, model)
    await app_ctx.plugin(AgentLoopPlugin())

    loop = app_ctx.get(AGENT_LOOP_SERVICE)
    storage = app_ctx.get(STORAGE_SERVICE)
    binding = RunBinding(
        engine_type='harness.loop',
        engine_version='v1',
        engine_run_id='er-plan',
        engine_thread_id='sess-plan',
        tool_contract_version='auto',
        skill_snapshot_version='auto',
    )
    await loop.start(
        StartRunRequest(
            run_id='run-plan',
            session_id='sess-plan',
            owner_id='user-1',
            messages=(ChatMessage(role='user', content='Plan and edit a.py'),),
            idempotency_key='idem-plan-1',
            binding=binding,
        )
    )

    # Stream until paused for exit_plan_mode approval
    seen_kinds: list[str] = []
    async for ev in loop.stream('run-plan', owner_id='user-1'):
        if hasattr(ev, 'kind'):
            seen_kinds.append(ev.kind)

    paused_status = await loop.get_status('run-plan', owner_id='user-1')
    assert paused_status is not None
    assert paused_status.status == 'waiting_approval'
    assert written == []
    assert 'plan.updated' in seen_kinds

    # Verify plan_mode_guidance was injected into prompt
    assert any(
        'PLAN' in str(m.content)
        for req in model.requests
        for m in req.messages
        if m.role == 'system'
    )

    # Approve and resume -> write_file now succeeds
    await loop.resume(
        'run-plan',
        owner_id='user-1',
        resolution={'approved': True, 'approver_id': 'user-1', 'reason': 'Approved'},
    )
    async for _ev in loop.stream('run-plan', owner_id='user-1', after_sequence=paused_status.latest_sequence):
        pass

    final_status = await loop.get_status('run-plan', owner_id='user-1')
    assert final_status is not None
    assert final_status.status == 'completed'
    assert written == ['a.py']

    page = await storage.list_events('run-plan', owner_id='user-1')
    plan_updated_events = [e for e in page.events if e.kind == 'plan.updated']
    assert len(plan_updated_events) >= 2
    assert plan_updated_events[-1].payload['phase'] == 'execute'
    assert plan_updated_events[-1].payload['approved'] is True
