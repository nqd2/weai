"""GuardedToolService combining registry, tool/guard bail policy, ledger, and output bounding."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from harness.plugins.tool_guard.config import ToolApprovalRequiredError, ToolGuardConfig
from harness.plugins.tool_guard.ledger import claim_or_replay, handle_execution_error
from harness.plugins.tool_guard.output_bound import bound_output, format_tool_output
from harness.plugins.tool_guard.policy import GuardedApprovalService, evaluate_policy, extract_pre_resolution
from harness.seams.approval import ApprovalDecision, ApprovalRequest
from harness.seams.artifacts import ArtifactService
from harness.seams.storage import StorageService
from harness.seams.tools import ToolDefinition, ToolExecutionContext, ToolHandler
from harness.seams.types import ToolInvocationRecord, ToolResultBlock

if TYPE_CHECKING:
    from harness.kernel.context import Context


class GuardedToolService:
    """ToolService combining tool/guard bail policy, tool/execute ledger, quarantine, and artifact bounding."""

    def __init__(
        self,
        *,
        kernel_ctx: Context,
        config: ToolGuardConfig,
        approval_service: GuardedApprovalService,
        storage: StorageService | None,
        artifacts: ArtifactService | None,
    ) -> None:
        self._kernel_ctx = kernel_ctx
        self._config = config
        self._approval_service = approval_service
        self._storage = storage
        self._artifacts = artifacts
        self._tools: dict[str, tuple[ToolDefinition, ToolHandler]] = {}

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> Callable[[], None]:
        """Register a tool and return a disposer callable."""
        self._tools[definition.name] = (definition, handler)

        def _unregister() -> None:
            current = self._tools.get(definition.name)
            if current is not None and current[1] is handler:
                self._tools.pop(definition.name, None)

        return _unregister

    def unregister(self, name: str) -> bool:
        """Unregister a tool by name."""
        return self._tools.pop(name, None) is not None

    def get(self, name: str) -> ToolDefinition | None:
        """Return tool metadata by name if registered."""
        entry = self._tools.get(name)
        return entry[0] if entry is not None else None

    def list_schemas(self) -> tuple[ToolDefinition, ...]:
        """Return all currently visible tool definitions."""
        return tuple(defn for defn, _ in self._tools.values())

    async def on_tool_guard(self, payload: Mapping[str, Any]) -> ApprovalDecision:
        """Default tool/guard bail listener evaluating policy rules."""
        tool_name = str(payload.get('tool_name', ''))
        arguments = payload.get('arguments') or {}
        definition = payload.get('definition')
        return evaluate_policy(
            self._config,
            tool_name,
            arguments if isinstance(arguments, Mapping) else {},
            definition if isinstance(definition, ToolDefinition) else None,
        )

    async def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock:
        """Execute a tool through guard, ledger, and output-bounding pipelines."""
        entry = self._tools.get(name)
        if entry is None:
            return ToolResultBlock(call_id=ctx.call_id, name=name, content=f'Unknown tool: {name}', is_error=True)
        definition, handler = entry

        denied = await self._enforce_guard(name, arguments, definition, ctx)
        if denied is not None:
            return denied

        raw_budget = ctx.metadata.get('remaining_budget_chars', self._config.max_output_chars)
        remaining_budget = max(64, int(raw_budget))
        exec_payload: dict[str, Any] = {
            'name': name,
            'arguments': dict(arguments),
            'definition': definition,
            'ctx': ctx,
            'remaining_budget_chars': remaining_budget,
        }

        async def _terminal(current: dict[str, Any]) -> ToolResultBlock:
            return await self._execute_with_ledger(
                name=str(current['name']),
                arguments=current['arguments'],
                definition=current['definition'],
                handler=handler,
                ctx=current['ctx'],
                remaining_budget_chars=int(current['remaining_budget_chars']),
            )

        return await self._kernel_ctx.events.waterfall('tool/execute', exec_payload, _terminal)

    async def _enforce_guard(
        self,
        name: str,
        arguments: Mapping[str, Any],
        definition: ToolDefinition,
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock | None:
        guard_payload = {
            'tool_name': name,
            'arguments': dict(arguments),
            'definition': definition,
            'ctx': ctx,
        }
        decision = await self._kernel_ctx.events.bail('tool/guard', guard_payload)
        if not isinstance(decision, ApprovalDecision):
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content='Denied: tool/guard produced no approval decision (fail-closed)',
                is_error=True,
            )
        if decision.decision == 'allow':
            return None
        if decision.decision == 'deny':
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=f'Denied by policy: {decision.reason or name}',
                is_error=True,
            )
        return await self._resolve_ask(name, arguments, decision, ctx)

    async def _resolve_ask(
        self,
        name: str,
        arguments: Mapping[str, Any],
        decision: ApprovalDecision,
        ctx: ToolExecutionContext,
    ) -> ToolResultBlock | None:
        pre = extract_pre_resolution(ctx, ctx.principal.user_id)
        if pre is not None:
            if pre.approved and pre.approver_id:
                return None
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=f'Denied by approver: {pre.reason or name}',
                is_error=True,
            )

        request = ApprovalRequest(
            request_id=f'{ctx.run_id}:{ctx.call_id}',
            run_id=ctx.run_id,
            session_id=ctx.session_id,
            owner_id=ctx.principal.user_id,
            action=name,
            tool_name=name,
            arguments=dict(arguments),
            reason=decision.reason,
        )
        if self._config.approval_handler is not None:
            resolution = await self._approval_service.request_approval(request)
            if resolution.approved and resolution.approver_id:
                return None
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=f'Approval rejected: {resolution.reason or name}',
                is_error=True,
            )
        if ctx.metadata.get('supports_approval_pause') or ctx.metadata.get('pause_on_ask'):
            raise ToolApprovalRequiredError(request)
        return ToolResultBlock(
            call_id=ctx.call_id,
            name=name,
            content='Denied: approval required without an approval handler (fail-closed)',
            is_error=True,
        )

    async def _execute_with_ledger(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        definition: ToolDefinition,
        handler: ToolHandler,
        ctx: ToolExecutionContext,
        remaining_budget_chars: int,
    ) -> ToolResultBlock:
        record = await claim_or_replay(self._storage, self._artifacts, name, arguments, ctx)
        if isinstance(record, ToolResultBlock):
            return record

        try:
            raw_result = await handler(arguments, ctx)
        except Exception as exc:
            if getattr(exc, 'pause_state', None) in ('waiting_approval', 'waiting_user_input'):
                raise
            return await handle_execution_error(self._storage, ctx.call_id, name, definition, exc, record)

        text, is_error, existing_ref = format_tool_output(raw_result)
        bounded_text, artifact_ref = await bound_output(
            artifacts=self._artifacts,
            max_output_chars=self._config.max_output_chars,
            text=text,
            existing_ref=existing_ref,
            owner_id=ctx.principal.user_id,
            remaining_budget_chars=remaining_budget_chars,
        )
        if self._storage is not None and record is not None:
            await self._storage.complete_tool_invocation(
                record.invocation_key,
                result=bounded_text,
                artifact_id=artifact_ref.artifact_id if artifact_ref else None,
            )
        return ToolResultBlock(
            call_id=ctx.call_id,
            name=name,
            content=bounded_text,
            is_error=is_error,
            artifact_ref=artifact_ref,
        )

    async def _claim_or_replay(
        self,
        name: str,
        arguments: Mapping[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolInvocationRecord | ToolResultBlock | None:
        return await claim_or_replay(self._storage, self._artifacts, name, arguments, ctx)
