"""Plan-mode state machine, write-gating tool/guard hook, and plan management tools."""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, model_validator

from harness.seams.approval import ApprovalDecision
from harness.seams.plan import (
    PLAN_SERVICE,
    ExecutionPhase,
    PlanService,
    PlanState,
    PlanStep,
    PlanStepStatus,
)
from harness.seams.prompt import PROMPT_SERVICE, PromptSection, PromptService
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService

if TYPE_CHECKING:
    from harness.kernel.context import Context

_VALID_PHASES: frozenset[str] = frozenset({'plan', 'execute', 'review'})
_VALID_STEP_STATUSES: frozenset[str] = frozenset({'pending', 'in_progress', 'completed', 'skipped', 'failed'})
_PLAN_STATE_TOOLS: frozenset[str] = frozenset({'update_plan', 'enter_plan_mode', 'exit_plan_mode'})
_PLAN_FILE_EDIT_TOOLS: frozenset[str] = frozenset({'write_file', 'edit_file'})
_DEFAULT_PLAN_FILE_PATTERNS: tuple[str, ...] = ('.harness/plans/*', '*.plan.md', 'plans/*')


class PlanModeConfig(BaseModel):
    """Strict configuration schema for PlanModePlugin."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    default_phase: ExecutionPhase = 'execute'
    require_approval_on_exit: bool = True
    review_blocks_mutations: bool = True
    plan_file_patterns: tuple[str, ...] = _DEFAULT_PLAN_FILE_PATTERNS
    allowed_plan_tools: tuple[str, ...] = ()
    guard_priority: int = -100
    allow_priority: int = 95
    prompt_priority: int = 55
    pre_step_priority: int = -120
    prompt_section_id: str = 'plan_mode_guidance'

    @model_validator(mode='before')
    @classmethod
    def _coerce_none(cls, data: Any) -> Any:
        return {} if data is None else data


def _resolve_config(config: Any) -> PlanModeConfig:
    if config is None:
        return PlanModeConfig()
    if isinstance(config, PlanModeConfig):
        return config
    if isinstance(config, Mapping):
        return PlanModeConfig.model_validate(dict(config))
    raise TypeError(f'Unsupported PlanModePlugin config: {type(config).__name__}')


def _normalize_path(raw_path: str) -> str:
    return PurePosixPath(raw_path.replace('\\', '/').lstrip('./')).as_posix()


def _is_plan_file_target(arguments: Mapping[str, Any] | None, patterns: tuple[str, ...]) -> bool:
    if not arguments or not patterns:
        return False
    raw_path = arguments.get('path')
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    norm = _normalize_path(raw_path.strip())
    name = PurePosixPath(norm).name
    for pattern in patterns:
        norm_pat = _normalize_path(pattern)
        if fnmatch.fnmatchcase(norm, norm_pat) or fnmatch.fnmatchcase(name, norm_pat):
            return True
    return False


def _serialize_plan_state(state: PlanState, *, session_id: str | None = None) -> dict[str, Any]:
    return {
        'run_id': state.run_id,
        'session_id': session_id,
        'phase': state.phase,
        'approved': state.approved,
        'updated_at': state.updated_at.isoformat(),
        'steps': [
            {
                'step_id': step.step_id,
                'title': step.title,
                'description': step.description,
                'status': step.status,
            }
            for step in state.steps
        ],
    }


def _parse_steps(raw_steps: Sequence[Any]) -> tuple[PlanStep, ...]:
    parsed: list[PlanStep] = []
    for idx, item in enumerate(raw_steps, start=1):
        if isinstance(item, PlanStep):
            parsed.append(item)
            continue
        if not isinstance(item, Mapping):
            raise ValueError(f'Plan step #{idx} must be a mapping')
        step_id = str(item.get('step_id') or f'step-{idx}')
        title = str(item.get('title') or '').strip()
        if not title:
            raise ValueError(f'Plan step {step_id!r} requires a non-empty title')
        description = str(item.get('description') or '')
        status_raw = str(item.get('status') or 'pending')
        if status_raw not in _VALID_STEP_STATUSES:
            raise ValueError(f'Invalid plan step status {status_raw!r}')
        status: PlanStepStatus = status_raw  # type: ignore[assignment]
        parsed.append(PlanStep(step_id=step_id, title=title, description=description, status=status))
    return tuple(parsed)


def _format_guidance(phase: ExecutionPhase, state: PlanState | None) -> str:
    if phase == 'plan':
        header = (
            'Current mode: PLAN. Mutating workspace tools are blocked until the plan is approved and '
            'you transition via exit_plan_mode. Use read-only inspection, write/edit only explicit plan files, '
            'and maintain steps with update_plan.'
        )
    elif phase == 'review':
        header = (
            'Current mode: REVIEW. Inspect outputs and verify correctness with read-only tools. '
            'Use enter_plan_mode to start a new plan or exit_plan_mode to resume execution.'
        )
    else:
        header = 'Current mode: EXECUTE. Plan is active/approved; proceed with implementing the plan steps.'

    if state is None or not state.steps:
        return header
    lines = [header, 'Current plan steps:']
    for step in state.steps:
        desc = f' — {step.description}' if step.description else ''
        lines.append(f'- [{step.status}] {step.step_id}: {step.title}{desc}')
    return '\n'.join(lines)


class DefaultPlanService:
    """Run/session-scoped plan state machine, write gate, and event emitter."""

    def __init__(self, ctx: Context, config: PlanModeConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._plans: dict[str, tuple[str, PlanState]] = {}
        self._run_sessions: dict[str, str] = {}
        self._session_phases: dict[str, tuple[str, ExecutionPhase]] = {}

    def _storage(self) -> StorageService | None:
        return self._ctx.try_get(STORAGE_SERVICE)

    def _prompt(self) -> PromptService | None:
        return self._ctx.try_get(PROMPT_SERVICE)

    def _resolve_effective_phase(
        self,
        run_id: str,
        *,
        session_id: str | None = None,
    ) -> tuple[ExecutionPhase, PlanState | None]:
        entry = self._plans.get(run_id)
        if entry is not None:
            return entry[1].phase, entry[1]
        sess_key = session_id or self._run_sessions.get(run_id)
        if sess_key and sess_key in self._session_phases:
            return self._session_phases[sess_key][1], None
        return self._config.default_phase, None

    def _assert_run_owner(self, run_id: str, owner_id: str) -> PlanState | None:
        existing = self._plans.get(run_id)
        if existing is None:
            return None
        stored_owner, state = existing
        if stored_owner != owner_id:
            raise PermissionError(f'Principal {owner_id!r} does not own plan for run {run_id!r}')
        return state

    def _assert_session_owner(self, session_id: str | None, owner_id: str) -> ExecutionPhase | None:
        if not session_id:
            return None
        existing = self._session_phases.get(session_id)
        if existing is None:
            return None
        stored_owner, phase = existing
        if stored_owner != owner_id:
            raise PermissionError(f'Principal {owner_id!r} does not own session {session_id!r}')
        return phase

    async def _emit_plan_updated(self, state: PlanState, *, session_id: str | None) -> None:
        payload = _serialize_plan_state(state, session_id=session_id)
        storage = self._storage()
        effective_session = session_id or self._run_sessions.get(state.run_id) or state.run_id
        if storage is not None:
            try:
                status = await storage.get_run_status(state.run_id)
                if status is not None:
                    event = await storage.append_event(
                        state.run_id,
                        session_id=status.session_id or effective_session,
                        kind='plan.updated',
                        payload=payload,
                    )
                    self._ctx.events.emit('session/event', event)
            except Exception as exc:
                if type(exc).__name__ not in ('RunNotFoundError', 'StorageAccessError'):
                    raise
        self._ctx.events.emit('plan.updated', payload)

    async def get_plan(self, run_id: str, *, owner_id: str) -> PlanState | None:
        """Return the current plan state for ``run_id`` if any."""
        return self._assert_run_owner(run_id, owner_id)

    async def set_phase(
        self,
        run_id: str,
        *,
        owner_id: str,
        phase: ExecutionPhase,
        session_id: str | None = None,
        approved: bool | None = None,
    ) -> PlanState:
        """Transition a run between ``plan``, ``execute``, and ``review`` phases."""
        if phase not in _VALID_PHASES:
            raise ValueError(f'Invalid plan phase {phase!r}')
        prev = self._assert_run_owner(run_id, owner_id)
        self._assert_session_owner(session_id, owner_id)

        if approved is None:
            if phase == 'execute':
                next_approved = True
            elif phase == 'plan':
                next_approved = False
            else:
                next_approved = prev.approved if prev is not None else False
        else:
            next_approved = bool(approved)

        next_state = PlanState(
            run_id=run_id,
            phase=phase,
            steps=prev.steps if prev is not None else (),
            approved=next_approved,
        )
        self._plans[run_id] = (owner_id, next_state)
        eff_session = session_id or self._run_sessions.get(run_id)
        if eff_session:
            self._run_sessions[run_id] = eff_session
            self._session_phases[eff_session] = (owner_id, phase)
        await self._emit_plan_updated(next_state, session_id=eff_session)
        return next_state

    async def update_steps(
        self,
        run_id: str,
        *,
        owner_id: str,
        steps: Sequence[PlanStep],
        session_id: str | None = None,
    ) -> PlanState:
        """Replace the ordered plan checklist for ``run_id``."""
        prev = self._assert_run_owner(run_id, owner_id)
        sess_phase = self._assert_session_owner(session_id, owner_id)
        phase = prev.phase if prev is not None else (sess_phase or self._config.default_phase)
        approved = prev.approved if prev is not None else (phase == 'execute')

        next_state = PlanState(
            run_id=run_id,
            phase=phase,
            steps=tuple(steps),
            approved=approved,
        )
        self._plans[run_id] = (owner_id, next_state)
        eff_session = session_id or self._run_sessions.get(run_id)
        if eff_session:
            self._run_sessions[run_id] = eff_session
            self._session_phases.setdefault(eff_session, (owner_id, phase))
        await self._emit_plan_updated(next_state, session_id=eff_session)
        return next_state

    async def is_tool_allowed(
        self,
        run_id: str,
        *,
        tool_name: str,
        read_only: bool,
        session_id: str | None = None,
        arguments: Mapping[str, Any] | None = None,
    ) -> bool:
        """Return whether ``tool_name`` is permitted in the run's current phase."""
        phase, _ = self._resolve_effective_phase(run_id, session_id=session_id)
        if phase == 'execute':
            return True
        if phase == 'review' and not self._config.review_blocks_mutations:
            return True
        if read_only:
            return True
        if tool_name in _PLAN_STATE_TOOLS or tool_name in self._config.allowed_plan_tools:
            return True
        if tool_name in _PLAN_FILE_EDIT_TOOLS and _is_plan_file_target(
            arguments, self._config.plan_file_patterns
        ):
            return True
        return False

    async def on_tool_guard_deny(self, payload: Mapping[str, Any]) -> ApprovalDecision | None:
        """High-priority tool/guard bail listener blocking mutations during plan/review modes."""
        tool_name = str(payload.get('tool_name', ''))
        arguments = payload.get('arguments')
        args_map = arguments if isinstance(arguments, Mapping) else {}
        definition = payload.get('definition')
        exec_ctx = payload.get('ctx')
        run_id = getattr(exec_ctx, 'run_id', None) or str(payload.get('run_id', ''))
        session_id = getattr(exec_ctx, 'session_id', None) or payload.get('session_id')

        if 'mutates' in payload:
            mutates = bool(payload['mutates'])
        elif definition is not None:
            mutates = bool(getattr(definition, 'mutates', not getattr(definition, 'read_only', False)))
        else:
            mutates = True

        phase, _ = self._resolve_effective_phase(run_id, session_id=session_id)
        if tool_name == 'exit_plan_mode' and phase == 'plan' and self._config.require_approval_on_exit:
            return ApprovalDecision(
                decision='ask',
                reason='Exiting plan mode to execute requires explicit user approval',
            )

        if not mutates:
            return None

        allowed = await self.is_tool_allowed(
            run_id,
            tool_name=tool_name,
            read_only=False,
            session_id=session_id,
            arguments=args_map,
        )
        if not allowed:
            return ApprovalDecision(
                decision='deny',
                reason=f'Tool {tool_name!r} is blocked while in {phase} mode',
            )
        return None

    async def on_tool_guard_allow_plan_tools(self, payload: Mapping[str, Any]) -> ApprovalDecision | None:
        """Allow explicit plan-state and plan-file tools without triggering interactive ask."""
        tool_name = str(payload.get('tool_name', ''))
        arguments = payload.get('arguments')
        args_map = arguments if isinstance(arguments, Mapping) else {}
        exec_ctx = payload.get('ctx')
        run_id = getattr(exec_ctx, 'run_id', None) or str(payload.get('run_id', ''))
        session_id = getattr(exec_ctx, 'session_id', None) or payload.get('session_id')
        phase, _ = self._resolve_effective_phase(run_id, session_id=session_id)

        if tool_name in ('enter_plan_mode', 'update_plan'):
            return ApprovalDecision(decision='allow', reason=f'Plan-state tool {tool_name!r} allowed')
        if (
            phase == 'plan'
            and tool_name in _PLAN_FILE_EDIT_TOOLS
            and _is_plan_file_target(args_map, self._config.plan_file_patterns)
        ):
            return ApprovalDecision(decision='allow', reason='Plan-file update allowed during plan mode')
        return None

    async def on_pre_step(self, payload: Any, nxt: Callable[[Any], Any]) -> Any:
        """Update PromptService guidance section with active run/session plan phase before assembly."""
        if not isinstance(payload, dict):
            return await nxt(payload)
        run_id = str(payload.get('run_id', ''))
        session_id = payload.get('session_id')
        phase, state = self._resolve_effective_phase(
            run_id,
            session_id=str(session_id) if session_id is not None else None,
        )
        variables = dict(payload.get('prompt_variables') or {})
        variables['plan_phase'] = phase
        payload['prompt_variables'] = variables

        prompt = self._prompt()
        if prompt is not None:
            prompt.register_section(
                PromptSection(
                    section_id=self._config.prompt_section_id,
                    title='Plan Mode Guidance',
                    content=_format_guidance(phase, state),
                    priority=self._config.prompt_priority,
                    required=False,
                )
            )
        return await nxt(payload)


def _build_plan_tool_specs(
    service: DefaultPlanService,
    config: PlanModeConfig,
) -> tuple[tuple[ToolDefinition, Callable[[Mapping[str, Any], ToolExecutionContext], Any]], ...]:
    async def _update_plan(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        raw_steps = args.get('steps')
        if not isinstance(raw_steps, Sequence) or isinstance(raw_steps, (str, bytes)):
            raise ValueError('steps must be a sequence of step objects')
        steps = _parse_steps(raw_steps)
        state = await service.update_steps(
            ctx.run_id,
            owner_id=ctx.principal.user_id,
            steps=steps,
            session_id=ctx.session_id,
        )
        return json.dumps(_serialize_plan_state(state, session_id=ctx.session_id), ensure_ascii=False)

    async def _enter_plan_mode(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        state = await service.set_phase(
            ctx.run_id,
            owner_id=ctx.principal.user_id,
            phase='plan',
            session_id=ctx.session_id,
            approved=False,
        )
        payload = _serialize_plan_state(state, session_id=ctx.session_id)
        if args.get('reason'):
            payload['reason'] = str(args['reason'])
        return json.dumps(payload, ensure_ascii=False)

    async def _exit_plan_mode(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        target_raw = str(args.get('target_phase') or 'execute')
        if target_raw not in ('execute', 'review'):
            raise ValueError(f'exit_plan_mode target_phase must be execute or review, got {target_raw!r}')
        target: ExecutionPhase = target_raw  # type: ignore[assignment]
        state = await service.set_phase(
            ctx.run_id,
            owner_id=ctx.principal.user_id,
            phase=target,
            session_id=ctx.session_id,
            approved=True,
        )
        payload = _serialize_plan_state(state, session_id=ctx.session_id)
        if args.get('summary'):
            payload['summary'] = str(args['summary'])
        return json.dumps(payload, ensure_ascii=False)

    return (
        (
            ToolDefinition(
                name='update_plan',
                description='Create or update the ordered execution plan checklist for the current run.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'steps': {
                            'type': 'array',
                            'items': {
                                'type': 'object',
                                'properties': {
                                    'step_id': {'type': 'string'},
                                    'title': {'type': 'string'},
                                    'description': {'type': 'string'},
                                    'status': {
                                        'type': 'string',
                                        'enum': ['pending', 'in_progress', 'completed', 'skipped', 'failed'],
                                    },
                                },
                                'required': ['title'],
                            },
                        },
                    },
                    'required': ['steps'],
                },
                read_only=False,
                idempotent=True,
            ),
            _update_plan,
        ),
        (
            ToolDefinition(
                name='enter_plan_mode',
                description='Switch the current run/session into plan mode, blocking mutating tools.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'reason': {'type': 'string'}},
                },
                read_only=False,
                idempotent=True,
            ),
            _enter_plan_mode,
        ),
        (
            ToolDefinition(
                name='exit_plan_mode',
                description='Request approval to exit plan mode and transition to execute or review.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'summary': {'type': 'string'},
                        'target_phase': {'type': 'string', 'enum': ['execute', 'review']},
                    },
                },
                read_only=False,
                idempotent=True,
                requires_approval=config.require_approval_on_exit,
            ),
            _exit_plan_mode,
        ),
    )


class PlanModePlugin:
    """Plugin providing PLAN_SERVICE, tool/guard write gating, plan tools, and prompt guidance."""

    name: str = 'plan-mode'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = PlanModeConfig

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DefaultPlanService, hook tool/guard & agent/pre-step, and register plan tools."""
        resolved = _resolve_config(config)
        service = DefaultPlanService(ctx, resolved)
        ctx.provide(PLAN_SERVICE, service)

        ctx.events.on('tool/guard', service.on_tool_guard_deny, priority=resolved.guard_priority)
        ctx.events.on('tool/guard', service.on_tool_guard_allow_plan_tools, priority=resolved.allow_priority)
        ctx.events.on('agent/pre-step', service.on_pre_step, priority=resolved.pre_step_priority)

        def _mount_tools(tool_ctx: Context) -> None:
            tools: ToolService = tool_ctx.get(TOOL_SERVICE)
            for definition, handler in _build_plan_tool_specs(service, resolved):
                tool_ctx.scope.effect(tools.register(definition, handler))

        def _mount_prompt(prompt_ctx: Context) -> None:
            prompt: PromptService = prompt_ctx.get(PROMPT_SERVICE)
            disposer = prompt.register_section(
                PromptSection(
                    section_id=resolved.prompt_section_id,
                    title='Plan Mode Guidance',
                    content=_format_guidance(resolved.default_phase, None),
                    priority=resolved.prompt_priority,
                    required=False,
                )
            )
            prompt_ctx.scope.effect(disposer)

        ctx.inject((TOOL_SERVICE,), _mount_tools, name='plan-mode-tools')
        ctx.inject((PROMPT_SERVICE,), _mount_prompt, name='plan-mode-prompt')


assert isinstance(DefaultPlanService(None, PlanModeConfig()), PlanService)  # type: ignore[arg-type]
