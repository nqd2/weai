"""A2UI v1.0 protocol, catalog, security limit, and prompt guidance constants."""

from __future__ import annotations

import re

A2UI_PROTOCOL_VERSION = '1.0'
BASIC_CATALOG_ID = 'https://a2ui.org/specification/v1_0/basic_catalog.json'
WEAI_CATALOG_ID = 'https://weai.app/a2ui/catalogs/weai/v1/catalog.json'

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

WEAI_EXTENSION_COMPONENTS: frozenset[str] = frozenset(
    {
        'Metric',
        'Table',
        'Chart',
        'Badge',
    }
)

ALLOWED_COMPONENTS: frozenset[str] = STANDARD_COMPONENTS | WEAI_EXTENSION_COMPONENTS

_COMPONENT_ALIASES: dict[str, str] = {
    'Stat': 'Metric',
    'TextArea': 'TextField',
    'Select': 'ChoicePicker',
    'MultipleChoice': 'ChoicePicker',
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
    'AudioPlayer, Button, TextField (shortText/longText/number/obscured), CheckBox, ChoicePicker, Slider, DateTimeInput.\n'
    '- Supported WeAI extensions: Metric, Table, Chart (chartType: bar/line/pie/doughnut/area, with labels + datasets or data: {labels, datasets}), Badge.\n'
    '- Never attempt to approve or commit document revisions through A2UI actions.'
)
