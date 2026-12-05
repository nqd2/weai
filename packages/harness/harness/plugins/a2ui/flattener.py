"""Ergonomic nested A2UI component flattener and root ID rewriting."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from harness.plugins.a2ui.catalog import (
    STANDARD_COMPONENTS,
    A2UIConfig,
)
from harness.plugins.a2ui.validators import (
    is_safe_url,
    normalize_checks,
    normalize_dynamic_value,
    validate_pointer_path,
)


class ComponentFlattener:
    """Flatten ergonomic nested components & normalize v0.8/v0.9 aliases to canonical v1.0."""

    def __init__(self, errors: list[str], *, config: A2UIConfig | None = None) -> None:
        self.errors = errors
        self.config = config or A2UIConfig()
        self.extension_components = frozenset(self.config.extension_components)
        self.allowed_components = STANDARD_COMPONENTS | self.extension_components
        self.aliases = dict(self.config.component_aliases)
        self.forbidden_actions = frozenset(a.lower() for a in self.config.forbidden_action_names)
        self.extension_catalog_id = self.config.extension_catalog_id or self.config.catalog_id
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
        """Flatten and validate a single component tree into canonical v1.0 adjacency list entries."""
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
            if self.aliases.get(candidate_type, candidate_type) in self.allowed_components:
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
        canonical_type = self.aliases.get(raw_type, raw_type)
        if canonical_type not in self.allowed_components:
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
            comp['@checks'] = normalize_checks(
                comp['@checks'],
                self.errors,
                context=f'{comp_id}.@checks',
                max_regex_len=self.config.max_regex_len,
            )

        if canonical_type in self.extension_components and '@catalogId' not in comp:
            comp['@catalogId'] = self.extension_catalog_id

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
                    validate_pointer_path(tpl['path'], self.errors, context=f'{comp_id}.children.path')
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
                    tab_dict['title'] = normalize_dynamic_value(
                        tab_dict['title'], self.errors, context=f'{comp_id}.tabs[{idx}].title'
                    )
                norm_tabs.append(tab_dict)
            comp['tabs'] = norm_tabs

        # Normalize dynamic props & validate URLs / actions
        for prop_key, prop_val in list(comp.items()):
            if prop_key in {'id', 'component', '@catalogId', '@checks', 'children', 'tabs', 'child', 'trigger', 'action'}:
                continue
            comp[prop_key] = normalize_dynamic_value(prop_val, self.errors, context=f'{comp_id}.{prop_key}')

        if canonical_type in {'Image', 'Video', 'AudioPlayer'}:
            url_val = comp.get('url')
            if isinstance(url_val, str) and not is_safe_url(url_val):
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
            elif name.lower() in self.forbidden_actions:
                self.errors.append(
                    f'{comp_id}.action.event.name {name!r} is forbidden ({self.config.forbidden_action_reason})'
                )
            else:
                self.actions.append(name)
            if isinstance(ev.get('context'), Mapping):
                ev['context'] = normalize_dynamic_value(
                    ev['context'], self.errors, context=f'{comp_id}.action.event.context'
                )
            norm['event'] = ev
        elif 'name' in norm and isinstance(norm['name'], str):
            # Shorthand action: {"name": "submit_filter", "context": {...}}
            name = norm['name'].strip()
            if not name:
                self.errors.append(f'{comp_id}.action.name must be non-empty')
            elif name.lower() in self.forbidden_actions:
                self.errors.append(
                    f'{comp_id}.action.name {name!r} is forbidden ({self.config.forbidden_action_reason})'
                )
            else:
                self.actions.append(name)
            ctx_val = norm.get('context')
            ev = {'name': name}
            if isinstance(ctx_val, Mapping):
                ev['context'] = normalize_dynamic_value(ctx_val, self.errors, context=f'{comp_id}.action.context')
            norm = {'event': ev}
        elif 'functionCall' in norm and isinstance(norm['functionCall'], Mapping):
            fc = dict(norm['functionCall'])
            call_name = str(fc.get('call') or '').strip()
            if call_name.lower() in self.forbidden_actions:
                self.errors.append(
                    f'{comp_id}.action.functionCall.call {call_name!r} is forbidden ({self.config.forbidden_action_reason})'
                )
            if call_name == 'openUrl' and isinstance(fc.get('args'), Mapping):
                url = fc['args'].get('url')
                if isinstance(url, str) and not is_safe_url(url):
                    self.errors.append(f'{comp_id}.action.openUrl url uses disallowed scheme: {url!r}')
            norm['functionCall'] = fc
        else:
            self.errors.append(f'{comp_id}.action must specify "event" or "functionCall"')
        return norm


def rewrite_root_id(components: list[dict[str, Any]], root_id: str | None) -> list[dict[str, Any]]:
    """Rewrite a custom root_id and all references to it to canonical 'root'."""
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
