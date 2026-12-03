"""A2UI v1.0 declarative UI compiler, validator, and core tool plugin for the harness."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from harness.seams.prompt import PROMPT_SERVICE, PromptSection
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context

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


class A2UIValidationError(ValueError):
    """Raised when an A2UI payload violates schema, catalog, size, or security rules."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__('; '.join(self.errors))


@dataclass(frozen=True, slots=True)
class CompiledA2UISurface:
    """Validated canonical A2UI v1.0 surface ready for persistence and UI rendering."""

    surface_id: str
    title: str | None
    operation: str
    messages: list[dict[str, Any]]
    component_count: int
    actions: list[str]
    model_summary: dict[str, Any]
    embed_payload: dict[str, Any]


def _is_safe_url(raw_url: str) -> bool:
    url = raw_url.strip()
    if not url or any(ord(c) < 32 or ord(c) == 127 for c in raw_url):
        return False
    if url.startswith('/'):
        if url.startswith('//') or url.startswith('/\\'):
            return False
        return True
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if not scheme:
        return False
    return scheme in _SAFE_URL_SCHEMES


def _validate_pointer_path(path: str, errors: list[str], *, context: str) -> None:
    if not isinstance(path, str):
        errors.append(f'{context}: JSON pointer path must be a string')
        return
    if path == '':
        return
    segments = path.lstrip('/').split('/')
    for seg in segments:
        unescaped = seg.replace('~1', '/').replace('~0', '~')
        if unescaped in _FORBIDDEN_POINTER_SEGMENTS:
            errors.append(f'{context}: forbidden JSON pointer segment {unescaped!r}')


def _normalize_dynamic_value(value: Any, errors: list[str], *, context: str) -> Any:
    if isinstance(value, dict):
        if '@path' in value:
            _validate_pointer_path(value['@path'], errors, context=context)
            return dict(value)
        if 'path' in value and len(value) <= 3:
            _validate_pointer_path(value['path'], errors, context=context)
            normalized = {k: v for k, v in value.items() if k != 'path'}
            normalized['@path'] = value['path']
            for lit_key in ('literalString', 'literalNumber', 'literalBoolean', 'literalArray'):
                normalized.pop(lit_key, None)
            return normalized
        if '@call' in value:
            out = dict(value)
            if isinstance(out.get('args'), dict):
                out['args'] = {
                    k: _normalize_dynamic_value(v, errors, context=f'{context}.args.{k}')
                    for k, v in out['args'].items()
                }
            return out
        if 'call' in value:
            out = {k: v for k, v in value.items() if k != 'call'}
            out['@call'] = value['call']
            if isinstance(out.get('args'), dict):
                out['args'] = {
                    k: _normalize_dynamic_value(v, errors, context=f'{context}.args.{k}')
                    for k, v in out['args'].items()
                }
            return out
        for lit_key in ('literalString', 'literalNumber', 'literalBoolean', 'literalArray'):
            if lit_key in value:
                return value[lit_key]
        return {k: _normalize_dynamic_value(v, errors, context=f'{context}.{k}') for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_dynamic_value(item, errors, context=f'{context}[]') for item in value]
    return value


def _normalize_checks(checks: Any, errors: list[str], *, context: str) -> list[dict[str, Any]]:
    if not isinstance(checks, list):
        errors.append(f'{context}: @checks must be a list')
        return []
    out: list[dict[str, Any]] = []
    for idx, rule in enumerate(checks):
        if not isinstance(rule, Mapping):
            errors.append(f'{context}[{idx}]: check rule must be an object')
            continue
        norm_rule = dict(rule)
        cond = norm_rule.get('condition')
        if cond is not None:
            norm_rule['condition'] = _normalize_dynamic_value(cond, errors, context=f'{context}[{idx}].condition')
            _validate_check_condition(norm_rule['condition'], errors, context=f'{context}[{idx}]')
        out.append(norm_rule)
    return out


def _validate_check_condition(cond: Any, errors: list[str], *, context: str) -> None:
    if not isinstance(cond, Mapping):
        return
    call_name = cond.get('@call') or cond.get('call')
    args = cond.get('args') if isinstance(cond.get('args'), Mapping) else {}
    if call_name == 'regex':
        pattern = args.get('pattern')
        if not isinstance(pattern, str) or len(pattern) > MAX_REGEX_LEN:
            errors.append(f'{context}: regex pattern must be a string <= {MAX_REGEX_LEN} chars')
            return
        if _NESTED_QUANTIFIER_RE.search(pattern):
            errors.append(f'{context}: regex pattern rejected due to nested quantifier complexity')
            return
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f'{context}: invalid regex pattern ({exc})')
    for value in args.values():
        if isinstance(value, Mapping):
            _validate_check_condition(value, errors, context=context)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    _validate_check_condition(item, errors, context=context)


def _decode_v08_contents(contents: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for entry in contents:
        if not isinstance(entry, Mapping):
            continue
        key = entry.get('key')
        if not isinstance(key, str) or not key:
            continue
        if 'valueString' in entry:
            result[key] = entry['valueString']
        elif 'valueNumber' in entry:
            result[key] = entry['valueNumber']
        elif 'valueBoolean' in entry:
            result[key] = entry['valueBoolean']
        elif 'valueMap' in entry and isinstance(entry['valueMap'], list):
            result[key] = _decode_v08_contents(entry['valueMap'])
        elif 'value' in entry:
            result[key] = entry['value']
    return result


class _ComponentFlattener:
    """Flatten ergonomic nested components & normalize v0.8/v0.9 aliases to canonical v1.0."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        self.seen_ids: set[str] = set()
        self.flat: list[dict[str, Any]] = []
        self.actions: list[str] = []
        self._auto_counter = 0

    def _next_id(self, prefix: str) -> str:
        while True:
            self._auto_counter += 1
            candidate = f'{prefix}_{self._auto_counter}'
            if candidate not in self.seen_ids:
                return candidate

    def add_component(self, raw_comp: Any, *, suggested_id: str | None = None) -> str | None:
        if not isinstance(raw_comp, Mapping):
            self.errors.append('Each component must be a JSON object')
            return None

        comp = dict(raw_comp)
        comp_id = comp.get('id') or suggested_id or self._next_id('node')
        if not isinstance(comp_id, str) or not comp_id.strip():
            self.errors.append('Component id must be a non-empty string')
            return None
        comp_id = comp_id.strip()

        raw_type = comp.get('component')
        if not raw_type and isinstance(comp.get('type'), str) and comp['type'].strip():
            candidate_type = comp['type'].strip()
            if _COMPONENT_ALIASES.get(candidate_type, candidate_type) in ALLOWED_COMPONENTS:
                raw_type = comp.pop('type')
        # Handle v0.8 wrapped format: {"Text": {"text": ...}}
        if isinstance(raw_type, Mapping) and len(raw_type) == 1:
            type_name, inner_props = next(iter(raw_type.items()))
            comp.pop('component', None)
            if isinstance(inner_props, Mapping):
                comp.update(inner_props)
            raw_type = type_name

        if not isinstance(raw_type, str) or not raw_type.strip():
            self.errors.append(f'Component {comp_id!r} is missing "component" type name')
            return None

        raw_type = raw_type.strip()
        canonical_type = _COMPONENT_ALIASES.get(raw_type, raw_type)
        if canonical_type not in ALLOWED_COMPONENTS:
            self.errors.append(f'Component {comp_id!r} uses unsupported type {raw_type!r}')
            return None

        if raw_type == 'TextArea' and 'variant' not in comp:
            comp['variant'] = 'longText'

        comp['id'] = comp_id
        comp['component'] = canonical_type

        if 'usageHint' in comp and 'variant' not in comp:
            comp['variant'] = comp.pop('usageHint')
        if 'tabItems' in comp and 'tabs' not in comp:
            comp['tabs'] = comp.pop('tabItems')
        if 'axis' in comp and 'orientation' not in comp:
            comp['orientation'] = comp.pop('axis')
        if 'catalogId' in comp and '@catalogId' not in comp:
            comp['@catalogId'] = comp.pop('catalogId')
        if 'checks' in comp:
            existing_checks = comp.pop('checks')
            if '@checks' not in comp:
                comp['@checks'] = existing_checks
        if '@checks' in comp:
            comp['@checks'] = _normalize_checks(comp['@checks'], self.errors, context=f'{comp_id}.@checks')

        if canonical_type in WEAI_EXTENSION_COMPONENTS and '@catalogId' not in comp:
            comp['@catalogId'] = WEAI_CATALOG_ID

        # Desugar Button.label -> synthesized Text child
        if canonical_type == 'Button' and 'child' not in comp and 'label' in comp:
            label_val = comp.pop('label')
            label_id = f'{comp_id}__label'
            if label_id in self.seen_ids:
                label_id = self._next_id(f'{comp_id}__label')
            self.add_component({'id': label_id, 'component': 'Text', 'text': label_val})
            comp['child'] = label_id

        # Flatten child / children / tabs / modal references
        for single_key in ('child', 'trigger'):
            if single_key in comp and isinstance(comp[single_key], Mapping):
                child_id = self.add_component(comp[single_key], suggested_id=self._next_id(f'{comp_id}_{single_key}'))
                if child_id:
                    comp[single_key] = child_id

        if 'children' in comp:
            children_val = comp['children']
            if isinstance(children_val, list):
                resolved_ids: list[str] = []
                for idx, entry in enumerate(children_val):
                    if isinstance(entry, str):
                        resolved_ids.append(entry)
                    elif isinstance(entry, Mapping):
                        cid = self.add_component(entry, suggested_id=self._next_id(f'{comp_id}_item_{idx}'))
                        if cid:
                            resolved_ids.append(cid)
                    else:
                        self.errors.append(f'{comp_id}.children[{idx}] must be a component ID or object')
                comp['children'] = resolved_ids
            elif isinstance(children_val, Mapping):
                tpl = dict(children_val)
                if 'template' in tpl and isinstance(tpl['template'], Mapping):
                    inner_tpl = tpl.pop('template')
                    tpl.setdefault('componentId', inner_tpl.get('componentId'))
                    tpl.setdefault('path', inner_tpl.get('dataBinding') or inner_tpl.get('path'))
                if isinstance(tpl.get('component'), Mapping):
                    cid = self.add_component(tpl.pop('component'), suggested_id=self._next_id(f'{comp_id}_tpl'))
                    if cid:
                        tpl['componentId'] = cid
                if isinstance(tpl.get('path'), str):
                    _validate_pointer_path(tpl['path'], self.errors, context=f'{comp_id}.children.path')
                comp['children'] = tpl

        if canonical_type == 'Tabs' and isinstance(comp.get('tabs'), list):
            norm_tabs: list[dict[str, Any]] = []
            for idx, tab in enumerate(comp['tabs']):
                if not isinstance(tab, Mapping):
                    self.errors.append(f'{comp_id}.tabs[{idx}] must be an object')
                    continue
                tab_dict = dict(tab)
                if isinstance(tab_dict.get('child'), Mapping):
                    cid = self.add_component(tab_dict['child'], suggested_id=self._next_id(f'{comp_id}_tab_{idx}'))
                    if cid:
                        tab_dict['child'] = cid
                if 'title' in tab_dict:
                    tab_dict['title'] = _normalize_dynamic_value(
                        tab_dict['title'], self.errors, context=f'{comp_id}.tabs[{idx}].title'
                    )
                norm_tabs.append(tab_dict)
            comp['tabs'] = norm_tabs

        # Normalize dynamic props & validate URLs / actions
        for prop_key, prop_val in list(comp.items()):
            if prop_key in {'id', 'component', '@catalogId', '@checks', 'children', 'tabs', 'child', 'trigger', 'action'}:
                continue
            comp[prop_key] = _normalize_dynamic_value(prop_val, self.errors, context=f'{comp_id}.{prop_key}')

        if canonical_type in {'Image', 'Video', 'AudioPlayer'}:
            url_val = comp.get('url')
            if isinstance(url_val, str) and not _is_safe_url(url_val):
                self.errors.append(f'{comp_id}.url uses disallowed URL scheme: {url_val!r}')

        if 'action' in comp and isinstance(comp['action'], Mapping):
            comp['action'] = self._validate_action(comp['action'], comp_id=comp_id)

        if comp_id in self.seen_ids:
            self.errors.append(f'Duplicate component id {comp_id!r}')
            return comp_id

        self.seen_ids.add(comp_id)
        self.flat.append(comp)
        return comp_id

    def _validate_action(self, action: Mapping[str, Any], *, comp_id: str) -> dict[str, Any]:
        norm = dict(action)
        if 'event' in norm and isinstance(norm['event'], Mapping):
            ev = dict(norm['event'])
            name = str(ev.get('name') or '').strip()
            if not name:
                self.errors.append(f'{comp_id}.action.event.name must be non-empty')
            elif name.lower() in FORBIDDEN_ACTION_NAMES:
                self.errors.append(f'{comp_id}.action.event.name {name!r} is forbidden (Revision Service boundary)')
            else:
                self.actions.append(name)
            if isinstance(ev.get('context'), Mapping):
                ev['context'] = _normalize_dynamic_value(
                    ev['context'], self.errors, context=f'{comp_id}.action.event.context'
                )
            norm['event'] = ev
        elif 'name' in norm and isinstance(norm['name'], str):
            # Shorthand action: {"name": "submit_filter", "context": {...}}
            name = norm['name'].strip()
            if not name:
                self.errors.append(f'{comp_id}.action.name must be non-empty')
            elif name.lower() in FORBIDDEN_ACTION_NAMES:
                self.errors.append(f'{comp_id}.action.name {name!r} is forbidden (Revision Service boundary)')
            else:
                self.actions.append(name)
            ctx_val = norm.get('context')
            ev: dict[str, Any] = {'name': name}
            if isinstance(ctx_val, Mapping):
                ev['context'] = _normalize_dynamic_value(ctx_val, self.errors, context=f'{comp_id}.action.context')
            norm = {'event': ev}
        elif 'functionCall' in norm and isinstance(norm['functionCall'], Mapping):
            fc = dict(norm['functionCall'])
            call_name = str(fc.get('call') or '').strip()
            if call_name.lower() in FORBIDDEN_ACTION_NAMES:
                self.errors.append(f'{comp_id}.action.functionCall.call {call_name!r} is forbidden')
            if call_name == 'openUrl' and isinstance(fc.get('args'), Mapping):
                url = fc['args'].get('url')
                if isinstance(url, str) and not _is_safe_url(url):
                    self.errors.append(f'{comp_id}.action.openUrl url uses disallowed scheme: {url!r}')
            norm['functionCall'] = fc
        else:
            self.errors.append(f'{comp_id}.action must specify "event" or "functionCall"')
        return norm


def _collect_child_refs(comp: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ('child', 'trigger'):
        val = comp.get(key)
        if isinstance(val, str) and val:
            refs.append(val)
    children = comp.get('children')
    if isinstance(children, list):
        refs.extend(c for c in children if isinstance(c, str) and c)
    elif isinstance(children, Mapping):
        cid = children.get('componentId')
        if isinstance(cid, str) and cid:
            refs.append(cid)
    if comp.get('component') == 'Tabs' and isinstance(comp.get('tabs'), list):
        for tab in comp['tabs']:
            if isinstance(tab, Mapping) and isinstance(tab.get('child'), str) and tab['child']:
                refs.append(tab['child'])
    return refs


def _validate_component_graph(components: Sequence[Mapping[str, Any]], errors: list[str], *, require_root: bool) -> None:
    if len(components) > MAX_COMPONENTS:
        errors.append(f'Component count {len(components)} exceeds max {MAX_COMPONENTS}')
        return
    by_id = {str(c['id']): c for c in components if 'id' in c}
    if require_root and 'root' not in by_id:
        errors.append('createSurface requires a component with id="root"')
        return

    for cid, comp in by_id.items():
        for ref in _collect_child_refs(comp):
            if require_root and ref not in by_id:
                errors.append(f'Component {cid!r} references missing child id {ref!r}')

    if 'root' not in by_id:
        return

    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node_id: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            errors.append(f'Component tree exceeds max depth {MAX_DEPTH} at {node_id!r}')
            return
        if node_id in visiting:
            errors.append(f'Cycle detected involving component {node_id!r}')
            return
        if node_id in visited:
            return
        comp = by_id.get(node_id)
        if comp is None:
            return
        visiting.add(node_id)
        for child_id in _collect_child_refs(comp):
            _dfs(child_id, depth + 1)
        visiting.remove(node_id)
        visited.add(node_id)

    _dfs('root', 1)


def _rewrite_root_id(components: list[dict[str, Any]], root_id: str | None) -> list[dict[str, Any]]:
    if not root_id or root_id == 'root':
        return components
    if any(isinstance(c, Mapping) and c.get('id') == 'root' for c in components):
        return components

    rewritten: list[dict[str, Any]] = []
    for comp in components:
        if not isinstance(comp, Mapping):
            rewritten.append(comp)
            continue
        copy = dict(comp)
        if copy.get('id') == root_id:
            copy['id'] = 'root'
        for key in ('child', 'trigger'):
            if copy.get(key) == root_id:
                copy[key] = 'root'
        if isinstance(copy.get('children'), list):
            copy['children'] = ['root' if c == root_id else c for c in copy['children']]
        elif isinstance(copy.get('children'), Mapping):
            tpl = dict(copy['children'])
            if tpl.get('componentId') == root_id:
                tpl['componentId'] = 'root'
            copy['children'] = tpl
        if isinstance(copy.get('tabs'), list):
            copy['tabs'] = [
                {**dict(t), 'child': 'root' if t.get('child') == root_id else t.get('child')}
                if isinstance(t, Mapping)
                else t
                for t in copy['tabs']
            ]
        rewritten.append(copy)
    return rewritten


def _normalize_raw_messages(
    raw_messages: Sequence[Mapping[str, Any]],
    *,
    default_surface_id: str | None,
    errors: list[str],
) -> tuple[str, list[dict[str, Any]], int, list[str], str | None]:
    normalized: list[dict[str, Any]] = []
    resolved_surface_id = default_surface_id or ''
    resolved_title: str | None = None
    all_components: list[dict[str, Any]] = []
    actions: list[str] = []
    has_create = False
    pending_root_hint: str | None = None

    for idx, msg in enumerate(raw_messages):
        if not isinstance(msg, Mapping):
            errors.append(f'messages[{idx}] must be an object')
            continue

        envelope: dict[str, Any] = {'version': A2UI_PROTOCOL_VERSION}
        if 'createSurface' in msg or 'beginRendering' in msg:
            body = dict(msg.get('createSurface') or msg.get('beginRendering') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].createSurface missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            body.setdefault('catalogId', WEAI_CATALOG_ID)
            root_hint = body.pop('root', None)
            if isinstance(root_hint, str) and root_hint.strip():
                pending_root_hint = root_hint.strip()
            if isinstance(body.get('components'), list):
                flattener = _ComponentFlattener(errors)
                raw_comps = _rewrite_root_id(list(body['components']), pending_root_hint)
                for raw_comp in raw_comps:
                    flattener.add_component(raw_comp)
                body['components'] = flattener.flat
                all_components.extend(flattener.flat)
                actions.extend(flattener.actions)
            if isinstance(body.get('dataModel'), Mapping):
                _validate_data_model_keys(body['dataModel'], errors, context=f'messages[{idx}].dataModel')
            if isinstance(body.get('@metadata'), Mapping) and isinstance(body['@metadata'].get('title'), str):
                resolved_title = body['@metadata']['title']
            envelope['createSurface'] = body
            has_create = True
        elif 'updateComponents' in msg or 'surfaceUpdate' in msg:
            body = dict(msg.get('updateComponents') or msg.get('surfaceUpdate') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].updateComponents missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            raw_list = body.get('components')
            if not isinstance(raw_list, list):
                errors.append(f'messages[{idx}].updateComponents.components must be a list')
            else:
                flattener = _ComponentFlattener(errors)
                raw_comps = _rewrite_root_id(list(raw_list), pending_root_hint)
                for raw_comp in raw_comps:
                    flattener.add_component(raw_comp)
                body['components'] = flattener.flat
                all_components.extend(flattener.flat)
                actions.extend(flattener.actions)
            envelope['updateComponents'] = body
        elif 'updateDataModel' in msg or 'dataModelUpdate' in msg:
            body = dict(msg.get('updateDataModel') or msg.get('dataModelUpdate') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].updateDataModel missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            if 'path' in body and body['path'] is not None:
                _validate_pointer_path(str(body['path']), errors, context=f'messages[{idx}].updateDataModel.path')
            if 'contents' in body and isinstance(body['contents'], list) and 'value' not in body:
                body['value'] = _decode_v08_contents(body.pop('contents'))
            elif 'value' not in body:
                # v0.9 omitted value means delete -> canonical v1.0 explicit null
                body['value'] = None
            if isinstance(body.get('value'), Mapping):
                _validate_data_model_keys(body['value'], errors, context=f'messages[{idx}].updateDataModel.value')
            envelope['updateDataModel'] = body
        elif 'deleteSurface' in msg:
            body = dict(msg['deleteSurface'] or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].deleteSurface missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            envelope['deleteSurface'] = body
        else:
            errors.append(f'messages[{idx}] has unknown A2UI envelope key')
            continue

        normalized.append(envelope)

    if all_components:
        _validate_component_graph(all_components, errors, require_root=has_create)

    return resolved_surface_id, normalized, len(all_components), actions, resolved_title


def _validate_data_model_keys(obj: Mapping[str, Any], errors: list[str], *, context: str) -> None:
    for key, val in obj.items():
        if key in _FORBIDDEN_POINTER_SEGMENTS:
            errors.append(f'{context}: forbidden key {key!r}')
        if isinstance(val, Mapping):
            _validate_data_model_keys(val, errors, context=f'{context}.{key}')
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, Mapping):
                    _validate_data_model_keys(item, errors, context=f'{context}.{key}[{idx}]')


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
) -> CompiledA2UISurface:
    """Compile ergonomic or raw A2UI v0.9/v1.0 inputs into canonical validated A2UI v1.0."""
    errors: list[str] = []

    if messages is not None:
        resolved_sid, canonical_messages, comp_count, actions, msg_title = _normalize_raw_messages(
            messages, default_surface_id=surface_id, errors=errors
        )
        final_title = title or msg_title
        op_name = operation
    else:
        resolved_sid = str(surface_id or '').strip()
        if not resolved_sid:
            errors.append('surface_id is required when messages is not provided')
        op_name = str(operation or 'create_or_update').strip()
        if op_name not in {'create_or_update', 'update_components', 'update_data_model', 'delete'}:
            errors.append(f'Unsupported A2UI operation {op_name!r}')

        canonical_messages = []
        comp_count = 0
        actions = []
        final_title = title

        if data_model is not None:
            if not isinstance(data_model, Mapping):
                errors.append('data_model must be a JSON object')
            else:
                _validate_data_model_keys(data_model, errors, context='data_model')

        if op_name == 'delete':
            canonical_messages.append({'version': A2UI_PROTOCOL_VERSION, 'deleteSurface': {'surfaceId': resolved_sid}})
        elif op_name == 'update_data_model':
            if data_model is None:
                errors.append('update_data_model requires data_model')
            else:
                canonical_messages.append(
                    {
                        'version': A2UI_PROTOCOL_VERSION,
                        'updateDataModel': {'surfaceId': resolved_sid, 'value': dict(data_model)},
                    }
                )
        else:
            if not isinstance(components, Sequence) or isinstance(components, (str, bytes)) or len(components) == 0:
                errors.append(f'{op_name} requires a non-empty components list')
                flat_components: list[dict[str, Any]] = []
            else:
                flattener = _ComponentFlattener(errors)
                rewritten = _rewrite_root_id(list(components), root_id)
                for raw_comp in rewritten:
                    flattener.add_component(raw_comp)
                flat_components = flattener.flat
                actions = flattener.actions
                comp_count = len(flat_components)
                _validate_component_graph(
                    flat_components,
                    errors,
                    require_root=(op_name == 'create_or_update'),
                )

            if op_name == 'create_or_update':
                create_body: dict[str, Any] = {
                    'surfaceId': resolved_sid,
                    'catalogId': WEAI_CATALOG_ID,
                    'components': flat_components,
                }
                if send_data_model:
                    create_body['sendDataModel'] = True
                if isinstance(data_model, Mapping):
                    create_body['dataModel'] = dict(data_model)
                if final_title:
                    create_body['@metadata'] = {'title': final_title}
                canonical_messages.append({'version': A2UI_PROTOCOL_VERSION, 'createSurface': create_body})
            elif op_name == 'update_components':
                canonical_messages.append(
                    {
                        'version': A2UI_PROTOCOL_VERSION,
                        'updateComponents': {'surfaceId': resolved_sid, 'components': flat_components},
                    }
                )
                if isinstance(data_model, Mapping):
                    canonical_messages.append(
                        {
                            'version': A2UI_PROTOCOL_VERSION,
                            'updateDataModel': {'surfaceId': resolved_sid, 'value': dict(data_model)},
                        }
                    )

    if not resolved_sid or not _SURFACE_ID_RE.match(resolved_sid):
        errors.append(f'Invalid surface_id {resolved_sid!r}; expected 1-128 chars matching [a-zA-Z0-9._:-]')

    if not canonical_messages and not errors:
        errors.append('No A2UI messages produced')

    embed_payload: dict[str, Any] = {
        'type': 'a2ui',
        'version': A2UI_PROTOCOL_VERSION,
        'surfaceId': resolved_sid,
        'messages': canonical_messages,
    }
    if final_title:
        embed_payload['title'] = final_title

    encoded_bytes = len(json.dumps(embed_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    if encoded_bytes > MAX_INLINE_BYTES:
        errors.append(f'Serialized A2UI payload size {encoded_bytes} bytes exceeds limit {MAX_INLINE_BYTES}')

    if errors:
        raise A2UIValidationError(errors)

    unique_actions = list(dict.fromkeys(actions))
    model_summary: dict[str, Any] = {
        'status': 'rendered',
        'surface_id': resolved_sid,
        'operation': op_name,
        'component_count': comp_count,
    }
    if final_title:
        model_summary['title'] = final_title
    if unique_actions:
        model_summary['actions'] = unique_actions

    return CompiledA2UISurface(
        surface_id=resolved_sid,
        title=final_title,
        operation=op_name,
        messages=canonical_messages,
        component_count=comp_count,
        actions=unique_actions,
        model_summary=model_summary,
        embed_payload=embed_payload,
    )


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
                    content=A2UI_PROMPT_GUIDANCE,
                    priority=65,
                    required=False,
                )
            )
            ctx.scope.effect(prompt_disposer)
