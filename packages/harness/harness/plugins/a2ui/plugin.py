"""Cordis plugin registering the `render_a2ui` tool and prompt guidance section."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from harness.plugins.a2ui.catalog import resolve_a2ui_config
from harness.plugins.a2ui.compiler import compile_and_validate_a2ui
from harness.plugins.a2ui.validators import A2UIValidationError
from harness.seams.prompt import PROMPT_SERVICE, PromptSection
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context

RENDER_A2UI_PARAMETERS_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'properties': {
        'surface_id': {
            'type': 'string',
            'description': 'Stable identifier for this UI surface (reuse across turns to update in-place).',
        },
        'title': {
            'type': 'string',
            'description': 'Short human-readable card title shown in the surface header.',
        },
        'operation': {
            'type': 'string',
            'enum': ['create_or_update', 'update_components', 'update_data_model', 'delete'],
            'description': 'Surface lifecycle operation. Defaults to create_or_update.',
        },
        'components': {
            'type': 'array',
            'items': {'type': 'object'},
            'description': 'Flat or nested list of A2UI components. Must contain id="root" for create_or_update.',
        },
        'data_model': {
            'type': 'object',
            'description': 'Initial or updated JSON data model bound via {"@path": "/..."} pointers.',
        },
        'root_id': {
            'type': 'string',
            'description': 'Optional component id to treat as "root" if not literally named "root".',
        },
        'send_data_model': {
            'type': 'boolean',
            'description': 'Include the current data model snapshot in outbound user action dispatches.',
        },
        'messages': {
            'type': 'array',
            'items': {'type': 'object'},
            'description': 'Optional raw A2UI v0.9/v1.0 envelope messages instead of single-surface args.',
        },
    },
    'required': ['surface_id'],
}


class A2UIToolPlugin:
    """Harness plugin registering the read-only `render_a2ui` tool and prompt guidance."""

    name: str = 'harness-a2ui'
    inject = (TOOL_SERVICE,)
    optional = (PROMPT_SERVICE, STORAGE_SERVICE)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register render_a2ui tool and optional A2UI prompt guidance section."""
        resolved = resolve_a2ui_config(config)
        tools = ctx.get(TOOL_SERVICE)
        prompt = ctx.try_get(PROMPT_SERVICE)

        async def _handle_render_a2ui(arguments: Mapping[str, Any], exec_ctx: ToolExecutionContext) -> str:
            try:
                compiled = compile_and_validate_a2ui(
                    surface_id=arguments.get('surface_id'),
                    components=arguments.get('components'),
                    data_model=arguments.get('data_model'),
                    title=arguments.get('title'),
                    root_id=arguments.get('root_id'),
                    operation=str(arguments.get('operation') or 'create_or_update'),
                    send_data_model=bool(arguments.get('send_data_model', False)),
                    messages=arguments.get('messages'),
                    config=resolved,
                )
            except A2UIValidationError as exc:
                return json.dumps(
                    {'status': 'validation_error', 'message': str(exc), 'errors': exc.errors},
                    ensure_ascii=False,
                )

            storage = ctx.try_get(STORAGE_SERVICE)
            if storage is not None and exec_ctx.run_id and exec_ctx.session_id:
                event = await storage.append_event(
                    exec_ctx.run_id,
                    session_id=exec_ctx.session_id,
                    kind='ui/a2ui_surface',
                    payload=compiled.embed_payload,
                )
                ctx.events.emit('session/event', event)

            return json.dumps(compiled.model_summary, ensure_ascii=False)

        disposer = tools.register(
            ToolDefinition(
                name='render_a2ui',
                description=(
                    'Render an interactive A2UI v1.0 surface (forms, KPIs, charts, sortable tables, cards) '
                    'directly inside the chat response.'
                ),
                parameters_schema=RENDER_A2UI_PARAMETERS_SCHEMA,
                read_only=True,
                idempotent=True,
                requires_approval=False,
            ),
            _handle_render_a2ui,
        )
        ctx.scope.effect(disposer)

        if prompt is not None:
            prompt_disposer = prompt.register_section(
                PromptSection(
                    section_id='harness.a2ui',
                    title='Interactive A2UI Rendering',
                    content=resolved.prompt_guidance,
                    priority=65,
                    required=False,
                )
            )
            ctx.scope.effect(prompt_disposer)
