"""Tests for ToolGuardLedgerPlugin (tool/guard, tool/execute, ledger, quarantine, output bounding)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from harness.kernel import Context
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.storage_sqlite.errors import QuarantinedInvocationError
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.tool_guard.config import (
    ToolApprovalRequiredError,
    ToolGuardConfig,
    ToolOutcomeUnknownError,
)
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest, ApprovalResolution
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import ConversationEngineBinding, Principal, RunBinding

_PRINCIPAL = Principal(user_id='user-alice')


async def _seed_run(ctx: Context, run_id: str = 'run-1') -> None:
    storage = ctx.get(STORAGE_SERVICE)
    conv_binding = ConversationEngineBinding(engine_type='harness.loop', engine_version='v1')
    run_binding = RunBinding(
        engine_type='harness.loop',
        engine_version='v1',
        engine_run_id=run_id,
        engine_thread_id='thread-1',
        tool_contract_version='1.0',
        skill_snapshot_version='1.0',
    )
    await storage.create_or_get_session('sess-1', owner_id=_PRINCIPAL.user_id, binding=conv_binding)
    await storage.create_or_get_run(
        run_id,
        session_id='sess-1',
        owner_id=_PRINCIPAL.user_id,
        binding=run_binding,
        idempotency_key=f'idem-{run_id}',
        request_hash='hash-1',
    )


def _tool_ctx(
    call_id: str = 'call-1',
    run_id: str = 'run-1',
    metadata: dict[str, Any] | None = None,
) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id=run_id,
        session_id='sess-1',
        call_id=call_id,
        principal=_PRINCIPAL,
        metadata=metadata or {},
    )


async def test_guard_modes_rules_and_fail_closed_approval(app_ctx: Context) -> None:
    calls: list[str] = []

    async def read_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        calls.append(f'read:{ctx.call_id}')
        return 'ok-read'

    async def write_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        calls.append(f'write:{ctx.call_id}')
        return 'ok-write'

    async def shell_handler(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        calls.append(f'shell:{ctx.call_id}')
        return 'ok-shell'

    def _register_sample_tools() -> None:
        tools = app_ctx.get(TOOL_SERVICE)
        tools.register(
            ToolDefinition(name='read_file', description='r', read_only=True, idempotent=True),
            read_handler,
        )
        tools.register(
            ToolDefinition(name='write_file', description='w', read_only=False, idempotent=True),
            write_handler,
        )
        tools.register(
            ToolDefinition(name='run_shell', description='s', read_only=False, idempotent=False),
            shell_handler,
        )

    # 1. ask mode without approval handler fails closed
    fork = await app_ctx.plugin(
        ToolGuardLedgerPlugin(),
        ToolGuardConfig(
            mode='ask',
            deny_patterns=('run_shell:*rm -rf*',),
            allow_patterns=('run_shell:git status*',),
        ),
    )
    _register_sample_tools()
    tools = app_ctx.get(TOOL_SERVICE)

    assert (await tools.invoke('read_file', {'path': 'a.txt'}, _tool_ctx('c1'))).is_error is False
    denied_ask = await tools.invoke('write_file', {'path': 'a.txt'}, _tool_ctx('c2'))
    assert denied_ask.is_error is True
    assert 'fail-closed' in str(denied_ask.content)
    assert (await tools.invoke('run_shell', {'command': 'git status'}, _tool_ctx('c3'))).is_error is False
    denied_rule = await tools.invoke('run_shell', {'command': 'rm -rf /'}, _tool_ctx('c4'))
    assert denied_rule.is_error is True
    assert 'deny rule' in str(denied_rule.content)
    assert calls == ['read:c1', 'shell:c3']

    # 2. supports_approval_pause raises ToolApprovalRequiredError, then resume succeeds
    with pytest.raises(ToolApprovalRequiredError) as exc_info:
        await tools.invoke(
            'write_file',
            {'path': 'a.txt'},
            _tool_ctx('c5', metadata={'supports_approval_pause': True}),
        )
    assert exc_info.value.pause_state == 'waiting_approval'

    resumed = await tools.invoke(
        'write_file',
        {'path': 'a.txt'},
        _tool_ctx(
            'c5',
            metadata={
                'approval_resolutions': {
                    'c5': ApprovalResolution(request_id='run-1:c5', approved=True, approver_id='user-alice'),
                }
            },
        ),
    )
    assert resumed.is_error is False
    assert resumed.content == 'ok-write'

    # 3. plan mode blocks mutating tools; auto-edit allows write_file but asks run_shell
    await fork.update(ToolGuardConfig(mode='plan'))
    _register_sample_tools()
    tools = app_ctx.get(TOOL_SERVICE)
    assert (await tools.invoke('write_file', {'path': 'x'}, _tool_ctx('c6'))).is_error is True

    await fork.update(
        ToolGuardConfig(
            mode='auto-edit',
            approval_handler=lambda req: ApprovalResolution(
                request_id=req.request_id,
                approved=True,
                approver_id='user-alice',
            ),
        )
    )
    _register_sample_tools()
    tools = app_ctx.get(TOOL_SERVICE)
    assert (await tools.invoke('write_file', {'path': 'x'}, _tool_ctx('c7'))).is_error is False
    assert (await tools.invoke('run_shell', {'command': 'ls'}, _tool_ctx('c8'))).is_error is False

    # ApprovalService evaluates consistently and fails closed without handler
    approval = app_ctx.get(APPROVAL_SERVICE)
    decision = await approval.evaluate(
        ApprovalRequest(request_id='r1', run_id='run-1', session_id='sess-1', owner_id='user-alice', action='run_shell')
    )
    assert decision.decision == 'ask'


async def test_ledger_dedup_quarantine_and_dynamic_artifact_bounding(app_ctx: Context, tmp_path: Path) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), tmp_path / 'ledger.db')
    await app_ctx.plugin(LocalArtifactPlugin(), tmp_path / 'artifacts')
    await app_ctx.plugin(
        ToolGuardLedgerPlugin(),
        ToolGuardConfig(mode='full', max_output_chars=16_000),
    )
    await _seed_run(app_ctx, 'run-1')

    exec_count = 0

    async def big_output_tool(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        nonlocal exec_count
        exec_count += 1
        return 'HEAD_' + ('X' * 5000) + '_TAIL'

    async def flaky_mutating_tool(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        raise TimeoutError('remote side effect timed out')

    tools = app_ctx.get(TOOL_SERVICE)
    storage = app_ctx.get(STORAGE_SERVICE)
    artifacts = app_ctx.get(ARTIFACT_SERVICE)

    tools.register(ToolDefinition(name='big_tool', description='big', read_only=True, idempotent=True), big_output_tool)
    tools.register(
        ToolDefinition(name='mut_tool', description='mut', read_only=False, idempotent=False),
        flaky_mutating_tool,
    )

    # Exceeds dynamic remaining budget (600 chars) -> stored in ArtifactService + bounded excerpt
    res1 = await tools.invoke('big_tool', {'k': 1}, _tool_ctx('call-big', metadata={'remaining_budget_chars': 600}))
    assert res1.is_error is False
    assert len(str(res1.content)) <= 600
    assert res1.artifact_ref is not None
    assert res1.artifact_ref.artifact_id in str(res1.content)
    assert 'read_artifact' in str(res1.content)
    assert 'HEAD_' in str(res1.content)
    assert '_TAIL' in str(res1.content)
    stored_bytes = await artifacts.read_bytes(res1.artifact_ref.artifact_id, owner_id=_PRINCIPAL.user_id)
    assert stored_bytes.decode('utf-8') == 'HEAD_' + ('X' * 5000) + '_TAIL'

    # Retry with same call_id & arguments -> deduplicated without re-running handler
    res2 = await tools.invoke('big_tool', {'k': 1}, _tool_ctx('call-big'))
    assert exec_count == 1
    assert res2.content == res1.content
    assert res2.artifact_ref is not None
    assert res2.artifact_ref.artifact_id == res1.artifact_ref.artifact_id

    # Uncertain timeout on non-idempotent tool -> quarantined outcome_unknown + run quarantined
    with pytest.raises(ToolOutcomeUnknownError):
        await tools.invoke('mut_tool', {'op': 'charge'}, _tool_ctx('call-mut'))

    run_status = await storage.get_run_status('run-1', owner_id=_PRINCIPAL.user_id)
    assert run_status is not None
    assert run_status.status == 'quarantined'

    # Subsequent tool invocations on quarantined run are blocked until reconciled
    with pytest.raises(QuarantinedInvocationError):
        await tools.invoke('big_tool', {'k': 2}, _tool_ctx('call-after-quarantine'))

    await storage.reconcile_tool_invocation(
        'run-1:call-mut',
        resolution='failed',
        error='verified not applied',
        reconciled_by='operator-1',
    )
    recovered_status = await storage.get_run_status('run-1', owner_id=_PRINCIPAL.user_id)
    assert recovered_status is not None
    assert recovered_status.status == 'recovering'


async def test_guarded_approval_service_public_policy_mutation_api() -> None:
    from harness.plugins.tool_guard.policy import GuardedApprovalService

    svc = GuardedApprovalService(ToolGuardConfig(mode='ask'))
    assert svc.config.mode == 'ask'

    req = ApprovalRequest(
        request_id='req-1',
        run_id='run-1',
        session_id='sess-1',
        owner_id=_PRINCIPAL.user_id,
        action='write_file',
        tool_name='write_file',
        arguments={'path': 'a.txt'},
    )
    assert (await svc.evaluate(req)).decision == 'ask'

    svc.set_permission_mode('plan')
    assert svc.config.mode == 'plan'
    assert (await svc.evaluate(req)).decision == 'deny'

    # Deduplicates patterns and preserves ordering
    svc.update_policy(mode='ask', add_allow=('write_file', 'write_file'))
    assert svc.config.allow_patterns == ('write_file',)
    assert (await svc.evaluate(req)).decision == 'allow'

    # Deny takes precedence over allow
    svc.update_policy(add_deny=('write_file',))
    assert (await svc.evaluate(req)).decision == 'deny'

    # Can update and clear approval_handler explicitly without touching _config
    def _approve(r: ApprovalRequest) -> ApprovalResolution:
        return ApprovalResolution(request_id=r.request_id, approved=True, approver_id=_PRINCIPAL.user_id)

    svc.update_policy(deny_patterns=(), allow_patterns=(), approval_handler=_approve)
    assert (await svc.request_approval(req)).approved is True
    svc.update_policy(approval_handler=None)
    res_closed = await svc.request_approval(req)
    assert res_closed.approved is False
    assert res_closed.approver_id == 'system:fail_closed'
