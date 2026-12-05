from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.skills.config import _resolve_config
from harness.plugins.skills.service import LocalSkillService
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context


class SkillsPlugin:
    """Plugin providing progressive-disclosure SKILL_SERVICE, catalog prompt injection, and load_skill tool."""

    name: str = 'skills'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount LocalSkillService, scan skill roots, and bind PromptService/ToolService reactively."""
        resolved = _resolve_config(config)
        service = LocalSkillService(ctx=ctx, config=resolved)
        ctx.provide(SKILL_SERVICE, service)
        await service.reload()

        if resolved.include_prompt_catalog:
            ctx.inject(
                [PROMPT_SERVICE],
                lambda inj_ctx: service.sync_prompt_catalog(inj_ctx.scope, inj_ctx.get(PROMPT_SERVICE)),
            )
        if resolved.register_load_tool:
            ctx.inject([TOOL_SERVICE], lambda inj_ctx: self._attach_tools(inj_ctx, service))

    def _attach_tools(self, inj_ctx: Context, service: LocalSkillService) -> None:
        tool_service = inj_ctx.get(TOOL_SERVICE)

        async def _load_skill_tool(arguments: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
            skill_id = str(arguments.get('skill_id', '')).strip()
            if not skill_id:
                raise ValueError('skill_id is required')
            raw_resource = arguments.get('resource_path')
            resource_path = str(raw_resource) if raw_resource is not None else None
            raw_version = arguments.get('version')
            version = str(raw_version) if raw_version is not None else None
            return await service.load_skill(
                skill_id,
                owner_id=tool_ctx.principal.user_id,
                resource_path=resource_path,
                version=version,
            )

        disposer = tool_service.register(
            ToolDefinition(
                name='load_skill',
                description='Load full SKILL.md instructions or a bundle resource file for an available skill.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'skill_id': {'type': 'string', 'description': 'Identifier of the skill to load.'},
                        'resource_path': {
                            'type': 'string',
                            'description': 'Optional relative path to a resource file inside the skill bundle.',
                        },
                        'version': {
                            'type': 'string',
                            'description': 'Optional pinned SHA-256 or declared version of the skill.',
                        },
                    },
                    'required': ['skill_id'],
                },
                read_only=True,
                idempotent=True,
                requires_approval=False,
            ),
            _load_skill_tool,
        )
        inj_ctx.scope.effect(disposer)
