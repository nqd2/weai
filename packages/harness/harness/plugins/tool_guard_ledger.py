"""Tool registry, fail-closed approval policy guard, durable ledger, and output-bounding plugin."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx

from harness.seams.approval import (
    APPROVAL_SERVICE,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResolution,
    ApprovalService,
)
from harness.seams.artifacts import ARTIFACT_SERVICE, ArtifactService
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolHandler
from harness.seams.types import ArtifactRef, ToolInvocationRecord, ToolResultBlock

if TYPE_CHECKING:
    from harness.kernel.context import Context

PermissionMode = Literal['plan', 'ask', 'auto-edit', 'full']
ApprovalHandler = Callable[[ApprovalRequest], Awaitable[ApprovalResolution] | ApprovalResolution]

_DEFAULT_AUTO_EDIT_TOOLS: tuple[str, ...] = ('write_file', 'edit_file')
_DEFAULT_MAX_OUTPUT_CHARS = 16_000


class ToolApprovalRequiredError(RuntimeError):
    """Raised when a tool requires interactive approval and the run supports pausing."""

    pause_state: str = 'waiting_approval'

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__(request.reason or f'Approval required for tool {request.tool_name!r}')
        self.request = request


class ToolOutcomeUnknownError(RuntimeError):
    """Raised when an external/mutating tool failure leaves its side effect uncertain."""

    is_quarantined: bool = True

    def __init__(self, message: str, *, invocation_key: str | None = None) -> None:
        super().__init__(message)
        self.invocation_key = invocation_key


@dataclass(frozen=True, slots=True)
class ToolGuardConfig:
    """Configuration for ToolGuardLedgerPlugin."""

    mode: PermissionMode = 'ask'
    allow_patterns: tuple[str, ...] = ()
    ask_patterns: tuple[str, ...] = ()
    deny_patterns: tuple[str, ...] = ()
    auto_edit_tools: tuple[str, ...] = _DEFAULT_AUTO_EDIT_TOOLS
    max_output_chars: int = _DEFAULT_MAX_OUTPUT_CHARS
    approval_handler: ApprovalHandler | None = None
    provide_approval_service: bool = True


def _resolve_config(config: Any) -> ToolGuardConfig:
    if config is None:
        return ToolGuardConfig()
    if isinstance(config, ToolGuardConfig):
        return config
    if isinstance(config, Mapping):
        return ToolGuardConfig(
            mode=config.get('mode', 'ask'),
            allow_patterns=tuple(str(p) for p in config.get('allow_patterns', ())),
            ask_patterns=tuple(str(p) for p in config.get('ask_patterns', ())),
            deny_patterns=tuple(str(p) for p in config.get('deny_patterns', ())),
            auto_edit_tools=tuple(str(t) for t in config.get('auto_edit_tools', _DEFAULT_AUTO_EDIT_TOOLS)),
            max_output_chars=int(config.get('max_output_chars', _DEFAULT_MAX_OUTPUT_CHARS)),
            approval_handler=config.get('approval_handler'),
            provide_approval_service=bool(config.get('provide_approval_service', True)),
        )
    raise TypeError(f'Unsupported ToolGuardLedgerPlugin config: {type(config).__name__}')


def _canonical_args_hash(arguments: Mapping[str, Any]) -> str:
    payload = json.dumps(dict(arguments), ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _match_targets(tool_name: str, arguments: Mapping[str, Any]) -> tuple[str, ...]:
    targets = [tool_name]
    for key in ('command', 'path', 'url'):
        val = arguments.get(key)
        if isinstance(val, str) and val:
            targets.append(f'{tool_name}:{val}')
    return tuple(targets)


def _matches_any_rule(tool_name: str, arguments: Mapping[str, Any], patterns: tuple[str, ...]) -> str | None:
    targets = _match_targets(tool_name, arguments)
    for pat in patterns:
        for target in targets:
            if fnmatch.fnmatchcase(target, pat):
                return pat
    return None


def _evaluate_policy(
    config: ToolGuardConfig,
    tool_name: str,
    arguments: Mapping[str, Any],
    definition: ToolDefinition | None,
) -> ApprovalDecision:
    deny_hit = _matches_any_rule(tool_name, arguments, config.deny_patterns)
    if deny_hit is not None:
        return ApprovalDecision(decision='deny', reason=f'Matched deny rule {deny_hit!r}')

    ask_hit = _matches_any_rule(tool_name, arguments, config.ask_patterns)
    if ask_hit is not None:
        return ApprovalDecision(decision='ask', reason=f'Matched ask rule {ask_hit!r}')

    allow_hit = _matches_any_rule(tool_name, arguments, config.allow_patterns)
    if allow_hit is not None:
        return ApprovalDecision(decision='allow', reason=f'Matched allow rule {allow_hit!r}')

    return _evaluate_mode_default(config, tool_name, definition)


def _evaluate_mode_default(
    config: ToolGuardConfig,
    tool_name: str,
    definition: ToolDefinition | None,
) -> ApprovalDecision:
    read_only = definition.read_only if definition is not None else False
    requires_approval = definition.requires_approval if definition is not None else True

    if config.mode == 'full':
        return ApprovalDecision(decision='allow', reason='Allowed in full mode')
    if config.mode == 'plan':
        if read_only and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Read-only tool allowed in plan mode')
        return ApprovalDecision(decision='deny', reason=f'Tool {tool_name!r} is blocked in plan mode')
    if config.mode == 'auto-edit':
        if read_only and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Read-only tool allowed in auto-edit mode')
        if tool_name in config.auto_edit_tools and not requires_approval:
            return ApprovalDecision(decision='allow', reason='Edit tool allowed in auto-edit mode')
        return ApprovalDecision(decision='ask', reason=f'Tool {tool_name!r} requires approval in auto-edit mode')

    if read_only and not requires_approval:
        return ApprovalDecision(decision='allow', reason='Read-only tool allowed in ask mode')
    return ApprovalDecision(decision='ask', reason=f'Tool {tool_name!r} requires approval in ask mode')


def _extract_pre_resolution(ctx: ToolExecutionContext, default_approver: str) -> ApprovalResolution | None:
    single = ctx.metadata.get('approval_resolution')
    if single is not None:
        return _coerce_resolution(ctx.call_id, single, default_approver)
    mapping = ctx.metadata.get('approval_resolutions') or ctx.metadata.get('approvals')
    if isinstance(mapping, Mapping) and ctx.call_id in mapping:
        return _coerce_resolution(ctx.call_id, mapping[ctx.call_id], default_approver)
    return None


def _coerce_resolution(call_id: str, raw: Any, default_approver: str) -> ApprovalResolution | None:
    if isinstance(raw, ApprovalResolution):
        return raw
    if isinstance(raw, bool):
        return ApprovalResolution(
            request_id=call_id,
            approved=raw,
            approver_id=default_approver,
            reason='Pre-resolved boolean approval',
        )
    if isinstance(raw, Mapping):
        return ApprovalResolution(
            request_id=str(raw.get('request_id', call_id)),
            approved=bool(raw.get('approved', False)),
            approver_id=str(raw.get('approver_id', '')),
            reason=str(raw.get('reason', '')),
        )
    return None


def _is_uncertain_failure(exc: BaseException, definition: ToolDefinition) -> bool:
    if isinstance(exc, ToolOutcomeUnknownError) or bool(getattr(exc, 'uncertain', False)):
        return True
    if definition.idempotent:
        return False
    return isinstance(
        exc,
        (
            TimeoutError,
            asyncio.TimeoutError,
            ConnectionError,
            BrokenPipeError,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    )


def _format_tool_output(raw_result: Any) -> tuple[str, bool, ArtifactRef | None]:
    if isinstance(raw_result, ToolResultBlock):
        if isinstance(raw_result.content, str):
            return raw_result.content, raw_result.is_error, raw_result.artifact_ref
        encoded = json.dumps(raw_result.content, ensure_ascii=False, default=str)
        return encoded, raw_result.is_error, raw_result.artifact_ref
    if isinstance(raw_result, str):
        return raw_result, False, None
    return json.dumps(raw_result, ensure_ascii=False, default=str), False, None


def _build_bounded_excerpt(text: str, budget_chars: int, artifact_id: str | None) -> str:
    if len(text) <= budget_chars:
        return text
    pointer = (
        f"\n... [truncated; full output stored in artifact_id={artifact_id}; "
        f"call read_artifact(artifact_id='{artifact_id}', offset=0, limit=24000)] ...\n"
        if artifact_id
        else '\n... [truncated to remaining output budget] ...\n'
    )
    if budget_chars <= len(pointer) + 16:
        if artifact_id:
            compact = f'[truncated; artifact_id={artifact_id}; use read_artifact]'
            return compact[:budget_chars]
        return text[:budget_chars]
    available = budget_chars - len(pointer)
    head_len = (available * 2) // 3
    tail_len = available - head_len
    suffix = text[-tail_len:] if tail_len > 0 else ''
    return f'{text[:head_len]}{pointer}{suffix}'


class GuardedApprovalService:
    """Fail-closed ApprovalService implementing declarative mode and pattern rules."""

    def __init__(self, config: ToolGuardConfig) -> None:
        self._config = config

    async def evaluate(self, request: ApprovalRequest) -> ApprovalDecision:
        """Evaluate whether ``request`` should be allowed, asked, or denied."""
        tool_name = request.tool_name or request.action
        return _evaluate_policy(self._config, tool_name, request.arguments, None)

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Invoke configured interactive approval handler or fail closed with rejection."""
        handler = self._config.approval_handler
        if handler is None:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=False,
                approver_id='system:fail_closed',
                reason='No approval handler configured',
            )
        result = handler(request)
        if inspect.isawaitable(result):
            return await result
        return result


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
        return _evaluate_policy(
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
        pre = _extract_pre_resolution(ctx, ctx.principal.user_id)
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
        record = await self._claim_or_replay(name, arguments, ctx)
        if isinstance(record, ToolResultBlock):
            return record

        try:
            raw_result = await handler(arguments, ctx)
        except Exception as exc:
            if getattr(exc, 'pause_state', None) in ('waiting_approval', 'waiting_user_input'):
                raise
            return await self._handle_execution_error(ctx.call_id, name, definition, exc, record)

        text, is_error, existing_ref = _format_tool_output(raw_result)
        bounded_text, artifact_ref = await self._bound_output(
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
        if self._storage is None:
            return None
        args_hash = _canonical_args_hash(arguments)
        record = await self._storage.claim_tool_invocation(
            ctx.run_id,
            call_id=ctx.call_id,
            tool_name=name,
            arguments_hash=args_hash,
            idempotency_key=ctx.metadata.get('idempotency_key'),
        )
        if record.status == 'completed':
            artifact_ref = None
            if record.artifact_id and self._artifacts is not None:
                artifact_ref = await self._artifacts.get_ref(record.artifact_id, owner_id=ctx.principal.user_id)
            content = '' if record.result is None else str(record.result)
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=content,
                is_error=False,
                artifact_ref=artifact_ref,
            )
        if record.status == 'failed':
            return ToolResultBlock(
                call_id=ctx.call_id,
                name=name,
                content=record.error or 'Tool invocation previously failed',
                is_error=True,
            )
        if record.status == 'outcome_unknown':
            raise ToolOutcomeUnknownError(
                record.error or f'Tool invocation {record.invocation_key!r} is quarantined (outcome_unknown)',
                invocation_key=record.invocation_key,
            )
        return record

    async def _handle_execution_error(
        self,
        call_id: str,
        name: str,
        definition: ToolDefinition,
        exc: Exception,
        record: ToolInvocationRecord | None,
    ) -> ToolResultBlock:
        uncertain = _is_uncertain_failure(exc, definition)
        if self._storage is not None and record is not None:
            await self._storage.fail_tool_invocation(
                record.invocation_key,
                error=str(exc),
                uncertain=uncertain,
            )
        if uncertain:
            raise ToolOutcomeUnknownError(
                f'Quarantined uncertain failure for {name}: {exc}',
                invocation_key=record.invocation_key if record else None,
            ) from exc
        return ToolResultBlock(
            call_id=call_id,
            name=name,
            content=f'Tool error ({type(exc).__name__}): {exc}',
            is_error=True,
        )

    async def _bound_output(
        self,
        *,
        text: str,
        existing_ref: ArtifactRef | None,
        owner_id: str,
        remaining_budget_chars: int,
    ) -> tuple[str, ArtifactRef | None]:
        budget = max(64, min(self._config.max_output_chars, remaining_budget_chars))
        if len(text) <= budget:
            return text, existing_ref
        artifact_ref = existing_ref
        if artifact_ref is None and self._artifacts is not None:
            artifact_ref = await self._artifacts.put_bytes(
                text.encode('utf-8'),
                owner_id=owner_id,
                content_type='text/plain; charset=utf-8',
            )
        bounded = _build_bounded_excerpt(text, budget, artifact_ref.artifact_id if artifact_ref else None)
        return bounded, artifact_ref


class ToolGuardLedgerPlugin:
    """Plugin providing TOOL_SERVICE and APPROVAL_SERVICE with durable ledger and guard hooks."""

    name: str = 'tool-guard-ledger'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (STORAGE_SERVICE, ARTIFACT_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount GuardedApprovalService, GuardedToolService, and tool/guard hook onto ``ctx``."""
        resolved = _resolve_config(config)
        storage = ctx.try_get(STORAGE_SERVICE)
        artifacts = ctx.try_get(ARTIFACT_SERVICE)
        approval_service = GuardedApprovalService(resolved)
        tool_service = GuardedToolService(
            kernel_ctx=ctx,
            config=resolved,
            approval_service=approval_service,
            storage=storage,
            artifacts=artifacts,
        )
        if resolved.provide_approval_service:
            ctx.provide(APPROVAL_SERVICE, approval_service)
        ctx.provide(TOOL_SERVICE, tool_service)
        ctx.events.on('tool/guard', tool_service.on_tool_guard, priority=100)


assert isinstance(GuardedApprovalService(ToolGuardConfig()), ApprovalService)
