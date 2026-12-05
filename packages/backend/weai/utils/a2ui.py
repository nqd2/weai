"""WeAI A2UI v1.0 helpers and WeAI catalog configuration wrapping the shared harness compiler."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from harness.plugins.a2ui.catalog import (
    A2UI_PROTOCOL_VERSION,
    STANDARD_COMPONENT_ALIASES,
    A2UIConfig,
)
from harness.plugins.a2ui.compiler import (
    CompiledA2UISurface,
)
from harness.plugins.a2ui.compiler import (
    compile_and_validate_a2ui as _harness_compile_and_validate_a2ui,
)
from harness.plugins.a2ui.validators import A2UIValidationError
from weai.utils.json_codec import JSONCodec

A2UI_SUMMARY_KEY = '__weai_a2ui_summary__'
A2UI_EMBED_KEY = '__weai_a2ui_embed__'

WEAI_CATALOG_ID = 'https://weai.app/a2ui/catalogs/weai/v1/catalog.json'

WEAI_EXTENSION_COMPONENTS: frozenset[str] = frozenset(
    {
        'Metric',
        'Table',
        'Chart',
        'Badge',
    }
)

WEAI_COMPONENT_ALIASES: dict[str, str] = {
    **STANDARD_COMPONENT_ALIASES,
    'Stat': 'Metric',
}

FORBIDDEN_ACTION_NAMES: frozenset[str] = frozenset(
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

A2UI_PROMPT_GUIDANCE = (
    'You have access to the `render_a2ui` tool to render rich interactive A2UI v1.0 interfaces '
    '(dashboards, KPI metrics, charts, sortable tables, interactive forms, and structured comparisons).\n'
    '- Use `render_a2ui` ONLY when an interactive form, structured comparison, KPI/chart visualization, '
    'or rich data table genuinely communicates better than plain Markdown prose or code blocks.\n'
    '- Prefer concise, focused surfaces with `surface_id` (reuse the same `surface_id` across turns to '
    'update an existing surface in-place via `operation="create_or_update"`, `"update_components"`, or `"update_data_model"`).\n'
    '- Every `create_or_update` surface MUST include a component with `id: "root"`. Bind interactive inputs '
    'with `{"@path": "/field"}` against `data_model`, and attach `action: {"event": {"name": "...", "context": {...}}}` to `Button`s.\n'
    '- Supported Basic components: Column, Row, List, Card, Tabs, Modal, Divider, Text, Image, Icon, Video, '
    'AudioPlayer, Button, TextField (shortText/longText/number/obscured), CheckBox, ChoicePicker, Slider, DateTimeInput.\n'
    '- Supported WeAI extensions: Metric, Table, Chart (chartType: bar/line/pie/doughnut/area, with labels + datasets or data: {labels, datasets}), Badge.\n'
    '- Never attempt to approve or commit document revisions through A2UI actions.'
)

WEAI_A2UI_CONFIG = A2UIConfig(
    catalog_id=WEAI_CATALOG_ID,
    extension_catalog_id=WEAI_CATALOG_ID,
    extension_components=WEAI_EXTENSION_COMPONENTS,
    component_aliases=WEAI_COMPONENT_ALIASES,
    forbidden_action_names=FORBIDDEN_ACTION_NAMES,
    forbidden_action_reason='disallowed revision action',
    prompt_guidance=A2UI_PROMPT_GUIDANCE,
)


def compile_and_validate_a2ui(
    *,
    surface_id: str | None = None,
    components: Sequence[Mapping[str, Any]] | None = None,
    data_model: Mapping[str, Any] | None = None,
    title: str | None = None,
    root_id: str | None = None,
    operation: str = 'create_or_update',
    send_data_model: bool = False,
    messages: Sequence[Mapping[str, Any]] | None = None,
    config: A2UIConfig | Mapping[str, Any] | None = None,
) -> CompiledA2UISurface:
    """Compile and validate A2UI surface inputs using WEAI_A2UI_CONFIG by default."""
    return _harness_compile_and_validate_a2ui(
        surface_id=surface_id,
        components=components,
        data_model=data_model,
        title=title,
        root_id=root_id,
        operation=operation,
        send_data_model=send_data_model,
        messages=messages,
        config=WEAI_A2UI_CONFIG if config is None else config,
    )


def split_a2ui_tool_result(value: Any) -> tuple[str, dict[str, Any]] | None:
    """Extract (model_summary_json, embed_payload) from a `render_a2ui` return value."""
    candidate = value
    if isinstance(candidate, str):
        stripped = candidate.strip()
        if not stripped.startswith('{'):
            return None
        try:
            candidate = JSONCodec.loads(stripped)
        except Exception:
            return None

    if not isinstance(candidate, Mapping):
        return None

    summary = candidate.get(A2UI_SUMMARY_KEY)
    embed = candidate.get(A2UI_EMBED_KEY)
    if not isinstance(summary, Mapping) or not isinstance(embed, Mapping):
        return None

    return JSONCodec.dumps(dict(summary), ensure_ascii=False), dict(embed)


__all__ = [
    'A2UI_EMBED_KEY',
    'A2UI_PROMPT_GUIDANCE',
    'A2UI_PROTOCOL_VERSION',
    'A2UI_SUMMARY_KEY',
    'A2UIValidationError',
    'CompiledA2UISurface',
    'FORBIDDEN_ACTION_NAMES',
    'WEAI_A2UI_CONFIG',
    'WEAI_CATALOG_ID',
    'WEAI_COMPONENT_ALIASES',
    'WEAI_EXTENSION_COMPONENTS',
    'compile_and_validate_a2ui',
    'split_a2ui_tool_result',
]
