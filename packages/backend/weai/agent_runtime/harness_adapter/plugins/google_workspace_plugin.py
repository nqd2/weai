"""WeAI Google Workspace tools and authorization."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService

from weai.integrations.google_workspace import CLI_SERVICE_NAMES, GOOGLE_WORKSPACE_CLI_SERVICES
from weai.utils.mcp.google_workspace_policy import cli_tool_policy, valid_proposal

from .common import _principal_to_user_dict, _wrap_weai_tool

if TYPE_CHECKING:
    from harness.kernel.context import Context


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
        from ...google_workspace_cli_tools import read_google_workspace_skill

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
                from ...google_workspace_cli_tools import authorize_cli_service

                await authorize_cli_service(exec_ctx.principal.user_id, cli)

            if executor is not None:
                return await executor(cli, namespace, command, args_list, timeout, exec_ctx)

            from ...google_workspace_cli_tools import CLI_TOOL_HANDLERS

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
