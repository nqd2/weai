"""WeAI domain plugins mounted onto harness seams (Document API, Sandbox, Google Workspace, Approval)."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from harness.plugins.execution import DockerSandboxExecutionPlugin
from harness.plugins.tool_guard.config import ToolApprovalRequiredError
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.plugins.tool_guard.service import GuardedToolService
from harness.seams.approval import (
    APPROVAL_SERVICE,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResolution,
    ApprovalService,
)
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.execution import ExecutionMode
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService

from weai.integrations.google_workspace import CLI_SERVICE_NAMES, GOOGLE_WORKSPACE_CLI_SERVICES
from weai.utils.ask_user import ASK_USER_NAME, normalize_ask_user_request
from weai.utils.mcp.google_workspace_policy import cli_tool_policy, valid_proposal

from ..repository import AgentRepository
from ..sandbox import SandboxClient

if TYPE_CHECKING:
    from harness.kernel.context import Context

_FORBIDDEN_REVISION_ACTIONS: frozenset[str] = frozenset(
    {
        'commit_preview',
        'commit_document',
        'rollback_document',
        'prepare_rollback_preview',
        'approve_preview',
        'reject_preview',
        'revision.commit',
        'revision.rollback',
        'revision.approve',
    }
)


class UserInputRequiredError(RuntimeError):
    """Raised when ask_user requires interactive principal input and pauses the run."""

    pause_state: str = 'waiting_user_input'

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__(request.reason or 'Interactive user input required')
        self.request = request


def _principal_to_user_dict(ctx: ToolExecutionContext) -> dict[str, Any]:
    roles = ctx.principal.roles
    role = roles[0] if roles else 'user'
    return {
        'id': ctx.principal.user_id,
        'role': role,
        'roles': list(roles),
        'group_ids': list(ctx.principal.group_ids),
        **dict(ctx.principal.metadata),
    }


def _wrap_weai_tool(fn_loader: Callable[[], Callable[..., Awaitable[Any]]]) -> Any:
    async def _handler(arguments: Mapping[str, Any], exec_ctx: ToolExecutionContext) -> Any:
        fn = fn_loader()
        kwargs = dict(arguments)
        sig = inspect.signature(fn)
        has_var_keyword = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        user_dict = _principal_to_user_dict(exec_ctx)
        meta = dict(exec_ctx.metadata)
        context_params = {
            '__user__': user_dict,
            '__chat_id__': meta.get('chat_id'),
            '__files__': meta.get('files'),
            '__resource_scope_ids__': meta.get('resource_scope_ids'),
            '__metadata__': meta,
            '__model__': meta.get('model'),
            '__event_emitter__': meta.get('event_emitter'),
        }
        for key, value in context_params.items():
            if (key in sig.parameters or has_var_keyword) and key not in kwargs:
                kwargs[key] = value
        return await fn(**kwargs)

    return _handler


# ---------------------------------------------------------------------------
# 1. WeAIDocumentPlugin (read / inspect / search / propose_edit / export ONLY)
# ---------------------------------------------------------------------------


_DOCUMENT_TOOL_SPECS: tuple[tuple[str, str, dict[str, Any], bool, bool], ...] = (
    (
        'list_editable_documents',
        'List documents attached to or explicitly scoped to this conversation.',
        {'type': 'object', 'properties': {}},
        True,
        True,
    ),
    (
        'inspect_document',
        'Inspect metadata, structure, and current revision for a scoped document.',
        {
            'type': 'object',
            'properties': {'document_id': {'type': 'string'}},
            'required': ['document_id'],
        },
        True,
        True,
    ),
    (
        'read_editable_document',
        'Read a bounded text section of a document allowed in this conversation.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'offset': {'type': 'integer', 'default': 0},
                'limit': {'type': 'integer', 'default': 20000},
            },
            'required': ['document_id'],
        },
        True,
        True,
    ),
    (
        'search_editable_document',
        'Search indexed document content and return versioned source evidence.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'query': {'type': 'string'},
                'limit': {'type': 'integer', 'default': 8},
            },
            'required': ['document_id', 'query'],
        },
        True,
        True,
    ),
    (
        'start_document_summary_task',
        'Start a resumable hierarchical summary for a scoped document version.',
        {
            'type': 'object',
            'properties': {'document_id': {'type': 'string'}},
            'required': ['document_id'],
        },
        True,
        False,
    ),
    (
        'get_document_task',
        'Read progress and a bounded evidence page for a document task.',
        {
            'type': 'object',
            'properties': {
                'task_id': {'type': 'string'},
                'evidence_offset': {'type': 'integer', 'default': 0},
            },
            'required': ['task_id'],
        },
        True,
        True,
    ),
    (
        'propose_document_edit',
        'Create a staged edit preview; a human approver must commit via Revision Service.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'operations': {'type': 'array', 'items': {'type': 'object'}},
            },
            'required': ['document_id', 'operations'],
        },
        False,
        False,
    ),
    (
        'export_document',
        'Export a read-only document view or download reference without mutating revisions.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'format': {'type': 'string', 'default': 'original'},
            },
            'required': ['document_id'],
        },
        True,
        True,
    ),
)


def _load_document_tool_fn(name: str) -> Callable[..., Awaitable[Any]]:
    from ..tools import document_read, document_tasks

    if name == 'inspect_document':
        async def _inspect(document_id: str, **kwargs: Any) -> Any:
            return await document_read.read_editable_document(document_id=document_id, offset=0, limit=2000, **kwargs)

        return _inspect
    if name == 'export_document':
        async def _export(document_id: str, format: str = 'original', **kwargs: Any) -> Any:  # noqa: A002
            docs = await document_read.list_editable_documents(**kwargs)
            match = next((item for item in docs if item.get('id') == document_id), None)
            if match is None:
                return {'error': 'Document not found in conversation scope', 'document_id': document_id}
            return {
                'document_id': document_id,
                'filename': match.get('filename'),
                'revision': match.get('revision'),
                'format': format,
                'download_url': f'/api/v1/agent-runtime/documents/{document_id}/content',
            }

        return _export
    fn_map = {
        'list_editable_documents': document_read.list_editable_documents,
        'read_editable_document': document_read.read_editable_document,
        'search_editable_document': document_read.search_editable_document,
        'start_document_summary_task': document_tasks.start_document_summary_task,
        'get_document_task': document_tasks.get_document_task,
        'propose_document_edit': document_tasks.propose_document_edit,
    }
    fn = fn_map.get(name)
    if fn is None:
        raise ValueError(f'Unknown document tool: {name!r}')
    return fn


class WeAIDocumentPlugin:
    """Registers ONLY read/inspect/search/propose_edit/export document tools; never commits revisions."""

    name: str = 'weai-document-api'
    inject: Sequence[Any] = (TOOL_SERVICE,)
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    def __init__(self, handlers: Mapping[str, Callable[..., Awaitable[Any]]] | None = None) -> None:
        self._custom_handlers = dict(handlers or {})

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register read/propose/export document tools and ResourceRequestPipeline pre-step hook."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        if not cfg.get('delegate_commits_to_revision_service', True):
            raise ValueError('WeAIDocumentPlugin requires delegate_commits_to_revision_service=True')

        tool_service: ToolService = ctx.get(TOOL_SERVICE)
        custom = dict(self._custom_handlers)
        if isinstance(cfg.get('handlers'), Mapping):
            custom.update(cfg['handlers'])

        for name, desc, schema, read_only, idempotent in _DOCUMENT_TOOL_SPECS:
            if name in _FORBIDDEN_REVISION_ACTIONS:
                continue
            defn = ToolDefinition(
                name=name,
                description=desc,
                parameters_schema=schema,
                read_only=read_only,
                idempotent=idempotent,
                requires_approval=False,
            )
            handler_override = custom.get(name)
            wrapped = _wrap_weai_tool(
                (lambda fn=handler_override: fn)
                if handler_override is not None
                else (lambda tool_name=name: _load_document_tool_fn(tool_name))
            )
            dispose = tool_service.register(defn, wrapped)
            ctx.scope.effect(dispose)

        async def _resource_pipeline_pre_step(payload: Any, nxt: Callable[[Any], Awaitable[Any]]) -> Any:
            if isinstance(payload, dict):
                meta = payload.get('metadata')
                if isinstance(meta, dict) and meta.get('resource_history_files') is not None:
                    from ..execution.pipeline import ResourceRequestPipeline

                    pipeline = ResourceRequestPipeline()
                    if meta.get('resource_execution_requested'):
                        if not pipeline.consume_model_call(meta):
                            raise HTTPException(
                                status_code=429,
                                detail='Resource task execution budget is exhausted.',
                            )
            return await nxt(payload)

        ctx.events.on('agent/pre-step', _resource_pipeline_pre_step, priority=-20)


# ---------------------------------------------------------------------------
# 2. WeAISandboxPlugin
# ---------------------------------------------------------------------------


class WeAISandboxPlugin:
    """Configures DockerSandboxExecutionPlugin using WeAI's SandboxClient URL and token."""

    name: str = 'weai-sandbox'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    def __init__(self, *, client: SandboxClient | None = None) -> None:
        self._client = client

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DockerSandboxExecutionPlugin with SandboxClient base URL and token."""
        import os

        cfg = dict(config) if isinstance(config, Mapping) else {}
        sandbox_client = cfg.get('sandbox_client') or self._client or SandboxClient()
        base_url = str(cfg.get('base_url') or getattr(sandbox_client, 'url', 'http://127.0.0.1:8765'))
        token = str(cfg.get('token') or os.getenv('AGENT_RUNTIME_SANDBOX_TOKEN', ''))
        mode: ExecutionMode = cfg.get('mode', 'read-only')
        docker_cfg = {
            'base_url': base_url,
            'token': token,
            'workspace_id': str(cfg.get('workspace_id', '')),
            'mode': mode,
            'timeout_s': float(cfg.get('timeout_s', 30.0)),
            'allow_network': bool(cfg.get('allow_network', False)),
            'allowed_commands': tuple(cfg.get('allowed_commands', ())),
            'client': cfg.get('http_client'),
        }
        await ctx.plugin(DockerSandboxExecutionPlugin(), docker_cfg, entry_id='weai:sandbox_docker')


# ---------------------------------------------------------------------------
# 3. WeAIGoogleWorkspacePlugin
# ---------------------------------------------------------------------------


GoogleAuthorizer = Callable[[str, str], Awaitable[Any]]
GoogleExecutor = Callable[[str, str, str, list[str] | None, int, ToolExecutionContext], Awaitable[Any]]


def _verify_google_mutate_call(
    cli: str,
    arguments: Mapping[str, Any],
    exec_ctx: ToolExecutionContext,
    *,
    require_signed_proposal: bool,
) -> None:
    meta = dict(exec_ctx.metadata)
    if meta.get('unattended'):
        raise HTTPException(
            403,
            {'code': 'unattended_mutate_blocked', 'message': 'Mutating Google Workspace actions require approval.'},
        )
    if require_signed_proposal:
        chat_id = str(meta.get('chat_id') or exec_ctx.session_id)
        message_id = str(meta.get('message_id') or exec_ctx.run_id)
        proposal = meta.get('workspace_proposal') or arguments.get('workspace_proposal')
        target = meta.get('workspace_target') or arguments.get('workspace_target')
        call_obj = {
            'call_id': exec_ctx.call_id,
            'name': f'{cli}_mutate',
            'arguments': dict(arguments),
            'workspace_target': target,
            'workspace_proposal': proposal,
        }
        if not valid_proposal(exec_ctx.principal.user_id, chat_id, message_id, call_obj):
            raise HTTPException(
                403,
                {
                    'code': 'invalid_workspace_proposal',
                    'message': 'Google Workspace mutation requires a valid signed proposal.',
                },
            )
        expected_url = GOOGLE_WORKSPACE_CLI_SERVICES[cli]['target_url']
        if isinstance(target, Mapping) and target.get('url') not in (None, expected_url):
            raise HTTPException(
                409,
                {'code': 'workspace_binding_changed', 'message': 'Google Workspace target URL mismatch.'},
            )


class WeAIGoogleWorkspacePlugin:
    """Mounts google_workspace_cli_tools with per-call RBAC and signed proposal verification."""

    name: str = 'weai-google-workspace'
    inject: Sequence[Any] = (TOOL_SERVICE,)
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register Google Workspace CLI tools and skill reader on TOOL_SERVICE."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        tool_service: ToolService = ctx.get(TOOL_SERVICE)
        services = tuple(cfg.get('services') or CLI_SERVICE_NAMES)
        require_signed_proposal = bool(cfg.get('require_signed_proposal', True))
        authorizer: GoogleAuthorizer | None = cfg.get('authorizer')
        executor: GoogleExecutor | None = cfg.get('executor')

        for cli in services:
            if cli not in GOOGLE_WORKSPACE_CLI_SERVICES:
                continue
            for namespace in ('readonly', 'mutate'):
                tool_name = f'{cli}_{namespace}'
                defn = ToolDefinition(
                    name=tool_name,
                    description=f'Run {namespace} Google {cli} CLI command.',
                    parameters_schema={
                        'type': 'object',
                        'properties': {
                            'command': {'type': 'string'},
                            'args': {'type': 'array', 'items': {'type': 'string'}},
                            'timeout_seconds': {'type': 'integer', 'default': 45 if namespace == 'readonly' else 60},
                        },
                        'required': ['command'],
                    },
                    read_only=(namespace == 'readonly'),
                    idempotent=(namespace == 'readonly'),
                    requires_approval=(namespace == 'mutate'),
                )
                handler = self._make_cli_handler(
                    cli=cli,
                    namespace=namespace,
                    require_signed_proposal=require_signed_proposal,
                    authorizer=authorizer,
                    executor=executor,
                )
                ctx.scope.effect(tool_service.register(defn, handler))

        skill_defn = ToolDefinition(
            name='read_google_workspace_skill',
            description='Read bundled Google Workspace CLI instructions or reference Markdown files.',
            parameters_schema={
                'type': 'object',
                'properties': {
                    'service': {'type': 'string'},
                    'path': {'type': 'string', 'default': 'SKILL.md'},
                    'offset': {'type': 'integer', 'default': 0},
                    'limit': {'type': 'integer', 'default': 6000},
                },
                'required': ['service'],
            },
            read_only=True,
            idempotent=True,
            requires_approval=False,
        )
        skill_handler = _wrap_weai_tool(lambda: self._load_skill_reader())
        ctx.scope.effect(tool_service.register(skill_defn, skill_handler))

        from harness.seams.prompt import PROMPT_SERVICE, PromptSection

        prompt_service = ctx.try_get(PROMPT_SERVICE)
        if prompt_service is not None:
            services_label = ', '.join(self._config.services)
            prompt_service.register_section(
                PromptSection(
                    section_id='weai.google_workspace_cli',
                    priority=65,
                    content=(
                        f'Google Workspace CLI tools are active for: {services_label}.\n'
                        '- Call `read_google_workspace_skill(service=...)` before unfamiliar commands.\n'
                        '- For structured Google Sheets: export `.xlsx` (`gdrive_readonly`) + inspect via '
                        '`inspect_xlsx.py`, check live formulas (`--value-render-option FORMULA --json`), '
                        'stage narrow input-only JSON (`data`, not `values`) in `work/batch.json` for '
                        '`gsheets_mutate("batch", ...)`, and verify calculated cells & `inspect-cell` after write.'
                    ),
                )
            )

    @staticmethod
    def _load_skill_reader() -> Callable[..., Awaitable[Any]]:
        from ..google_workspace_cli_tools import read_google_workspace_skill

        return read_google_workspace_skill

    @staticmethod
    def _make_cli_handler(
        *,
        cli: str,
        namespace: str,
        require_signed_proposal: bool,
        authorizer: GoogleAuthorizer | None,
        executor: GoogleExecutor | None,
    ) -> Any:
        async def _handler(arguments: Mapping[str, Any], exec_ctx: ToolExecutionContext) -> Any:
            command = str(arguments.get('command') or '').strip()
            raw_args = arguments.get('args')
            args_list = [str(x) for x in raw_args] if isinstance(raw_args, Sequence) else None
            timeout = int(arguments.get('timeout_seconds') or (45 if namespace == 'readonly' else 60))

            if cli_tool_policy(cli, namespace, command) == 'blocked':
                raise HTTPException(
                    403,
                    {
                        'code': 'unsupported_workspace_cli_command',
                        'message': f'Command "{namespace} {command}" is not allowed for {cli}.',
                    },
                )
            if namespace == 'mutate':
                _verify_google_mutate_call(
                    cli, arguments, exec_ctx, require_signed_proposal=require_signed_proposal
                )
            if authorizer is not None:
                await authorizer(exec_ctx.principal.user_id, cli)
            else:
                from ..google_workspace_cli_tools import authorize_cli_service

                await authorize_cli_service(exec_ctx.principal.user_id, cli)

            if executor is not None:
                return await executor(cli, namespace, command, args_list, timeout, exec_ctx)

            from ..google_workspace_cli_tools import CLI_TOOL_HANDLERS

            ro_fn, mut_fn = CLI_TOOL_HANDLERS[cli]
            target_fn = ro_fn if namespace == 'readonly' else mut_fn
            meta = dict(exec_ctx.metadata)
            return await target_fn(
                command=command,
                args=args_list,
                timeout_seconds=timeout,
                __user__=_principal_to_user_dict(exec_ctx),
                __chat_id__=meta.get('chat_id'),
                __files__=meta.get('files'),
                __resource_scope_ids__=meta.get('resource_scope_ids'),
                __metadata__=meta,
                __workspace_target__=meta.get('workspace_target'),
            )

        return _handler


# ---------------------------------------------------------------------------
# 4. WeAIApprovalPlugin & WeAIToolGuardPlugin
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeAIApprovalConfig:
    """Configuration for WeAIApprovalPlugin."""

    fail_closed: bool = True
    repository: AgentRepository | None = None
    approval_handler: Callable[[ApprovalRequest], Awaitable[ApprovalResolution] | ApprovalResolution] | None = None
    ask_user_handler: Callable[[ApprovalRequest, dict[str, Any]], Awaitable[ApprovalResolution]] | None = None
    pause_fn: Callable[[str, str, list[dict[str, Any]], dict[str, Any], dict[str, Any]], Awaitable[None]] | None = None


_READONLY_PREFIXES = ('list_', 'read_', 'search_', 'inspect_', 'get_', 'export_')


class WeAIApprovalService(ApprovalService):
    """Bridges APPROVAL_SERVICE to WeAI pause_for_tool_approval / record_tool_approval / ask_user."""

    def __init__(self, config: WeAIApprovalConfig) -> None:
        self._config = config

    async def evaluate(self, request: ApprovalRequest) -> ApprovalDecision:
        """Fail-closed evaluation; strictly rejects document Revision Service commit/rollback actions."""
        action = (request.tool_name or request.action or '').strip()
        if action in _FORBIDDEN_REVISION_ACTIONS:
            return ApprovalDecision(
                decision='deny',
                reason=f'Document commit/rollback action {action!r} is reserved for RevisionService.',
            )
        if action == ASK_USER_NAME:
            return ApprovalDecision(decision='ask', reason='User input requested via ask_user')
        if action == 'render_a2ui' or action.endswith('_readonly') or action.startswith(_READONLY_PREFIXES):
            return ApprovalDecision(decision='allow', reason='Read-only action allowed')
        if self._config.fail_closed:
            return ApprovalDecision(decision='ask', reason=f'Action {action!r} requires explicit principal approval')
        return ApprovalDecision(decision='ask', reason=f'Action {action!r} requires approval')

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Bridge approval or ask_user pause/record lifecycle without touching RevisionService."""
        action = (request.tool_name or request.action or '').strip()
        if action in _FORBIDDEN_REVISION_ACTIONS:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=False,
                approver_id='system:revision_boundary',
                reason='Document commit/rollback cannot be approved by AgentRuntime.',
            )

        if action == ASK_USER_NAME:
            normalized = normalize_ask_user_request(dict(request.arguments))
            if self._config.ask_user_handler is not None:
                return await self._config.ask_user_handler(request, normalized)
            raise UserInputRequiredError(request)

        if self._config.approval_handler is not None:
            res = self._config.approval_handler(request)
            resolution = await res if inspect.isawaitable(res) else res
            await self._persist_decision(request, resolution)
            return resolution

        if self._config.pause_fn is not None:
            call_id = request.request_id.split(':', 1)[-1]
            await self._config.pause_fn(
                request.session_id,
                request.run_id,
                [
                    {
                        'type': 'function_call',
                        'id': call_id,
                        'call_id': call_id,
                        'name': action,
                        'arguments': dict(request.arguments),
                        'status': 'pending',
                    }
                ],
                {},
                {'user_id': request.owner_id, 'session_id': request.session_id},
            )
        raise ToolApprovalRequiredError(request)

    async def _persist_decision(self, request: ApprovalRequest, resolution: ApprovalResolution) -> None:
        if self._config.repository is None:
            return
        call_id = request.request_id.split(':', 1)[-1]
        decision = 'approved' if resolution.approved else 'rejected'
        try:
            await self._config.repository.record_tool_approval(
                request.run_id,
                owner_id=request.owner_id,
                call_id=call_id,
                tool_name=request.tool_name or request.action,
                arguments=dict(request.arguments),
                decision=decision,
                approved_by=resolution.approver_id or request.owner_id,
            )
        except HTTPException:
            # Run may be managed by harness StorageService rather than legacy AgentRepository turn rows.
            return


def _resolve_approval_config(
    config: Any,
    repository: AgentRepository | None,
    default: WeAIApprovalConfig | None = None,
) -> WeAIApprovalConfig:
    if isinstance(config, WeAIApprovalConfig):
        return config
    base: dict[str, Any] = (
        {
            'fail_closed': default.fail_closed,
            'repository': default.repository,
            'approval_handler': default.approval_handler,
            'ask_user_handler': default.ask_user_handler,
            'pause_fn': default.pause_fn,
        }
        if default is not None
        else {}
    )
    if isinstance(config, Mapping):
        base.update(config)
    elif config is not None:
        raise TypeError(f'Unsupported WeAIApprovalPlugin config: {type(config).__name__}')
    if base.get('repository') is None and repository is not None:
        base['repository'] = repository
    return WeAIApprovalConfig(
        fail_closed=bool(base.get('fail_closed', True)),
        repository=base.get('repository'),
        approval_handler=base.get('approval_handler'),
        ask_user_handler=base.get('ask_user_handler'),
        pause_fn=base.get('pause_fn'),
    )


class WeAIApprovalPlugin:
    """Plugin providing APPROVAL_SERVICE bridged to WeAI tool approval and ask_user."""

    name: str = 'weai-approval-bridge'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (STORAGE_SERVICE,)
    config_schema: type[Any] | None = None

    def __init__(self, config: WeAIApprovalConfig | None = None) -> None:
        self._default_config = config

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Provide WeAIApprovalService under APPROVAL_SERVICE and enforce fail-closed tool/guard."""
        storage = ctx.try_get(STORAGE_SERVICE)
        repo = getattr(storage, 'repository', None) if storage is not None else None
        resolved = _resolve_approval_config(config, repo, self._default_config)
        service = WeAIApprovalService(resolved)
        ctx.provide(APPROVAL_SERVICE, service)

        async def _guard(payload: Mapping[str, Any]) -> ApprovalDecision | None:
            exec_ctx = payload.get('ctx')
            tool_name = str(payload.get('tool_name', ''))
            args = payload.get('arguments') or {}
            if tool_name in _FORBIDDEN_REVISION_ACTIONS:
                return ApprovalDecision(decision='deny', reason='Revision Service actions are not agent tools')
            if isinstance(ctx.try_get(TOOL_SERVICE), GuardedToolService):
                # Let ToolGuardLedgerPlugin evaluate allow/ask/deny patterns and mode rules.
                return None
            defn = payload.get('definition')
            if defn is not None and getattr(defn, 'read_only', False) and not getattr(defn, 'requires_approval', False):
                return ApprovalDecision(decision='allow', reason='Read-only tool allowed')
            req = ApprovalRequest(
                request_id=f'{getattr(exec_ctx, "run_id", "")}:{getattr(exec_ctx, "call_id", "")}',
                run_id=str(getattr(exec_ctx, 'run_id', '')),
                session_id=str(getattr(exec_ctx, 'session_id', '')),
                owner_id=str(getattr(getattr(exec_ctx, 'principal', None), 'user_id', '')),
                action=tool_name,
                tool_name=tool_name,
                arguments=dict(args) if isinstance(args, Mapping) else {},
            )
            return await service.evaluate(req)

        ctx.events.on('tool/guard', _guard, priority=10)


class WeAIToolGuardPlugin:
    """Profile plugin for ``weai.tool_guard`` mounting ToolGuardLedgerPlugin cleanly."""

    name: str = 'weai-tool-guard'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (STORAGE_SERVICE, ARTIFACT_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount ToolGuardLedgerPlugin while preserving WeAIApprovalPlugin if already provided."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        existing_approval = ctx.try_get(APPROVAL_SERVICE)
        guard_cfg = {
            'mode': cfg.get('mode', 'ask'),
            'allow_patterns': tuple(cfg.get('allow_patterns', ())),
            'ask_patterns': tuple(cfg.get('ask_patterns', ())),
            'deny_patterns': tuple(cfg.get('deny_patterns', ())),
            'max_output_chars': int(cfg.get('max_output_chars', 16_000)),
            'approval_handler': cfg.get('approval_handler'),
            'provide_approval_service': existing_approval is None and bool(cfg.get('provide_approval_service', True)),
        }
        await ctx.plugin(ToolGuardLedgerPlugin(), guard_cfg, entry_id='weai:tool_guard_ledger')


class WeAIA2UIPlugin:
    """Profile plugin for ``weai.a2ui`` mounting A2UIToolPlugin with allow_code_plugins=false compatibility."""

    name: str = 'weai-a2ui'
    inject: Sequence[Any] = (TOOL_SERVICE,)
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        from harness.plugins.a2ui.catalog import A2UIConfig
        from harness.plugins.a2ui.plugin import A2UIToolPlugin
        from weai.utils.a2ui import (
            A2UI_PROMPT_GUIDANCE,
            FORBIDDEN_ACTION_NAMES,
            WEAI_A2UI_CONFIG,
            WEAI_CATALOG_ID,
            WEAI_COMPONENT_ALIASES,
            WEAI_EXTENSION_COMPONENTS,
        )

        if config is None or config == {}:
            resolved_cfg: Any = WEAI_A2UI_CONFIG
        elif isinstance(config, A2UIConfig):
            resolved_cfg = config
        elif isinstance(config, Mapping):
            resolved_cfg = {
                'catalog_id': WEAI_CATALOG_ID,
                'extension_catalog_id': WEAI_CATALOG_ID,
                'extension_components': WEAI_EXTENSION_COMPONENTS,
                'component_aliases': WEAI_COMPONENT_ALIASES,
                'forbidden_action_names': FORBIDDEN_ACTION_NAMES,
                'forbidden_action_reason': 'disallowed revision action',
                'prompt_guidance': A2UI_PROMPT_GUIDANCE,
                **dict(config),
            }
        else:
            resolved_cfg = config

        await ctx.plugin(A2UIToolPlugin(), resolved_cfg, entry_id='weai:a2ui_tool')


assert isinstance(WeAIApprovalService(WeAIApprovalConfig()), ApprovalService)
