"""LLM tool definitions and dispatch handlers for Creator Mode."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from harness.plugins.creator_mode.service import CreatorModeService
from harness.seams.approval import ApprovalResolution
from harness.seams.tools import ToolDefinition, ToolExecutionContext


def resolve_tool_approval(service: CreatorModeService, tool_ctx: ToolExecutionContext) -> ApprovalResolution | None:
    """Resolve approval for load_python_plugin from explicit metadata or guard-approved state."""
    raw_res = tool_ctx.metadata.get('approval_resolution')
    if isinstance(raw_res, ApprovalResolution):
        return raw_res
    resolutions = tool_ctx.metadata.get('approval_resolutions')
    if isinstance(resolutions, Mapping):
        maybe = resolutions.get(tool_ctx.call_id)
        if isinstance(maybe, ApprovalResolution):
            return maybe
        if maybe is True:
            return ApprovalResolution(
                request_id=tool_ctx.call_id,
                approved=True,
                approver_id=tool_ctx.principal.user_id,
                reason='Pre-approved by tool guard',
            )
    if service._consume_guard_approved(tool_ctx.run_id, tool_ctx.call_id):
        return ApprovalResolution(
            request_id=tool_ctx.call_id,
            approved=True,
            approver_id=tool_ctx.principal.user_id,
            reason='Approved via ToolService guard',
        )
    return None


async def dispatch_declarative(service: CreatorModeService, args: Mapping[str, Any]) -> dict[str, Any]:
    """Dispatch apply_declarative_plugin tool calls to Tier 1 CreatorModeService methods."""
    kind = str(args.get('kind', '')).strip()
    spec = args.get('spec')
    if not isinstance(spec, Mapping):
        raise ValueError('spec mapping is required')
    if kind == 'profile_patch':
        return await service.apply_profile_patch(spec)
    if kind == 'skill':
        return await service.register_declarative_skill(spec)
    if kind == 'mcp_server':
        return await service.register_declarative_mcp_server(spec)
    raise ValueError(f'Unsupported declarative plugin kind: {kind!r}')


def build_creator_tool_specs(
    service: CreatorModeService,
) -> tuple[tuple[ToolDefinition, Any], ...]:
    """Build the 6 Creator Mode tool definitions and async handlers."""
    async def _list_plugins(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> list[dict[str, Any]]:
        return service.list_active_plugins(owner_id=tool_ctx.principal.user_id)

    async def _inspect_services(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> list[dict[str, Any]]:
        return service.inspect_services()

    async def _list_layers(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return service.list_config_layers()

    async def _apply_declarative(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return await dispatch_declarative(service, args)

    async def _propose_code(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        proposal = await service.propose_python_plugin(args)
        return {
            'proposal_id': proposal.proposal_id,
            'name': proposal.name,
            'path': str(proposal.path),
            'sha256': proposal.sha256,
            'diff': proposal.diff,
            'mutates': proposal.mutates,
            'requires_approval': proposal.requires_approval,
        }

    async def _load_code(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return await service.load_python_plugin(
            args,
            owner_id=tool_ctx.principal.user_id,
            run_id=tool_ctx.run_id,
            session_id=tool_ctx.session_id,
            approval_resolution=resolve_tool_approval(service, tool_ctx),
        )

    return (
        (
            ToolDefinition(
                name='list_active_plugins',
                description='List active harness plugins and their redacted configurations.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _list_plugins,
        ),
        (
            ToolDefinition(
                name='inspect_services',
                description='Inspect mounted harness capability services visible in the current scope.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _inspect_services,
        ),
        (
            ToolDefinition(
                name='list_config_layers',
                description='List resolved config layers, effective profile, and runtime patches.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _list_layers,
        ),
        (
            ToolDefinition(
                name='apply_declarative_plugin',
                description='Validate and hot-apply a Tier 1 declarative profile_patch, skill, or mcp_server.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'kind': {'type': 'string', 'enum': ['profile_patch', 'skill', 'mcp_server']},
                        'spec': {'type': 'object'},
                    },
                    'required': ['kind', 'spec'],
                },
                read_only=False,
                idempotent=False,
            ),
            _apply_declarative,
        ),
        (
            ToolDefinition(
                name='propose_python_plugin',
                description='Tier 2 (local only): AST-check and stage a candidate Python plugin in .harness/plugins.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'name': {'type': 'string'}, 'code': {'type': 'string'}},
                    'required': ['name', 'code'],
                },
                read_only=False,
                idempotent=False,
                requires_approval=True,
            ),
            _propose_code,
        ),
        (
            ToolDefinition(
                name='load_python_plugin',
                description='Tier 2 (local only): approve, import, and mount a staged Python plugin in a ForkScope.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'name': {'type': 'string'},
                        'entry_id': {'type': 'string'},
                        'config': {'type': 'object'},
                        'target_scope': {'type': 'string', 'enum': ['user', 'session', 'current']},
                    },
                    'required': ['name'],
                },
                read_only=False,
                idempotent=False,
                requires_approval=True,
            ),
            _load_code,
        ),
    )
