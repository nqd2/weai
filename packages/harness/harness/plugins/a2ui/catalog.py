"""A2UI v1.0 protocol, generic catalog, security limits, and injectable A2UIConfig."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

A2UI_PROTOCOL_VERSION = '1.0'
BASIC_CATALOG_ID = 'https://a2ui.org/specification/v1_0/basic_catalog.json'

STANDARD_COMPONENTS: frozenset[str] = frozenset(
    {
        'Column',
        'Row',
        'List',
        'Card',
        'Tabs',
        'Modal',
        'Divider',
        'Text',
        'Image',
        'Icon',
        'Video',
        'AudioPlayer',
        'Button',
        'TextField',
        'CheckBox',
        'ChoicePicker',
        'Slider',
        'DateTimeInput',
    }
)

STANDARD_COMPONENT_ALIASES: dict[str, str] = {
    'TextArea': 'TextField',
    'Select': 'ChoicePicker',
    'MultipleChoice': 'ChoicePicker',
}

MAX_INLINE_BYTES = 24_576
MAX_COMPONENTS = 250
MAX_DEPTH = 12
MAX_REGEX_LEN = 256

_SURFACE_ID_RE = re.compile(r'^[a-zA-Z0-9._:-]{1,128}$')
_NESTED_QUANTIFIER_RE = re.compile(r'(\([^)]*[+*][^)]*\)\s*[+*?])|([+*]\s*[+*])')
_FORBIDDEN_POINTER_SEGMENTS = frozenset({'__proto__', 'constructor', 'prototype'})
_SAFE_URL_SCHEMES = frozenset({'https', 'http', 'mailto'})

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
    'AudioPlayer, Button, TextField (shortText/longText/number/obscured), CheckBox, ChoicePicker, Slider, DateTimeInput.'
)


@dataclass(frozen=True, slots=True)
class A2UIConfig:
    """Injectable catalog, extension component, and action policy configuration for A2UI."""

    catalog_id: str = BASIC_CATALOG_ID
    extension_catalog_id: str | None = None
    extension_components: frozenset[str] = frozenset()
    component_aliases: Mapping[str, str] = field(default_factory=lambda: dict(STANDARD_COMPONENT_ALIASES))
    forbidden_action_names: frozenset[str] = frozenset()
    forbidden_action_reason: str = 'disallowed action'
    prompt_guidance: str = A2UI_PROMPT_GUIDANCE
    max_inline_bytes: int = MAX_INLINE_BYTES
    max_components: int = MAX_COMPONENTS
    max_depth: int = MAX_DEPTH
    max_regex_len: int = MAX_REGEX_LEN


def resolve_a2ui_config(config: Any) -> A2UIConfig:
    """Normalize None, A2UIConfig, or Mapping plugin config into A2UIConfig."""
    if config is None:
        return A2UIConfig()
    if isinstance(config, A2UIConfig):
        return config
    if isinstance(config, Mapping):
        raw_ext = config.get('extension_components') or ()
        raw_aliases = config.get('component_aliases')
        aliases = dict(STANDARD_COMPONENT_ALIASES)
        if isinstance(raw_aliases, Mapping):
            aliases.update({str(k): str(v) for k, v in raw_aliases.items()})
        raw_forbidden = config.get('forbidden_action_names') or ()
        return A2UIConfig(
            catalog_id=str(config.get('catalog_id') or BASIC_CATALOG_ID),
            extension_catalog_id=(
                str(config['extension_catalog_id']) if config.get('extension_catalog_id') is not None else None
            ),
            extension_components=frozenset(str(c) for c in raw_ext),
            component_aliases=aliases,
            forbidden_action_names=frozenset(str(a).lower() for a in raw_forbidden),
            forbidden_action_reason=str(config.get('forbidden_action_reason') or 'disallowed action'),
            prompt_guidance=str(config.get('prompt_guidance') or A2UI_PROMPT_GUIDANCE),
            max_inline_bytes=int(config.get('max_inline_bytes', MAX_INLINE_BYTES)),
            max_components=int(config.get('max_components', MAX_COMPONENTS)),
            max_depth=int(config.get('max_depth', MAX_DEPTH)),
            max_regex_len=int(config.get('max_regex_len', MAX_REGEX_LEN)),
        )
    raise TypeError(f'Unsupported A2UIToolPlugin config: {type(config).__name__}')
