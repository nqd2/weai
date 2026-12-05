"""WeAI tool-guard and A2UI profile plugins."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.approval import APPROVAL_SERVICE
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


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
