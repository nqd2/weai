"""A2UI security, dynamic value normalization, data model, and component graph validators."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from harness.plugins.a2ui.catalog import (
    _FORBIDDEN_POINTER_SEGMENTS,
    _NESTED_QUANTIFIER_RE,
    _SAFE_URL_SCHEMES,
    MAX_COMPONENTS,
    MAX_DEPTH,
    MAX_REGEX_LEN,
)


class A2UIValidationError(ValueError):
    """Raised when an A2UI payload violates schema, catalog, size, or security rules."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__('; '.join(self.errors))


def is_safe_url(raw_url: str) -> bool:
    """Return True when raw_url uses a safe scheme or a relative single-slash path."""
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


def validate_pointer_path(path: str, errors: list[str], *, context: str) -> None:
    """Validate JSON pointer segments against prototype-pollution keys."""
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


def normalize_dynamic_value(value: Any, errors: list[str], *, context: str) -> Any:
    """Normalize v0.8/v0.9 dynamic bindings and literal wrappers to canonical v1.0."""
    if isinstance(value, dict):
        if '@path' in value:
            validate_pointer_path(value['@path'], errors, context=context)
            return dict(value)
        if 'path' in value and len(value) <= 3:
            validate_pointer_path(value['path'], errors, context=context)
            normalized = {k: v for k, v in value.items() if k != 'path'}
            normalized['@path'] = value['path']
            for lit_key in ('literalString', 'literalNumber', 'literalBoolean', 'literalArray'):
                normalized.pop(lit_key, None)
            return normalized
        if '@call' in value:
            out = dict(value)
            if isinstance(out.get('args'), dict):
                out['args'] = {
                    k: normalize_dynamic_value(v, errors, context=f'{context}.args.{k}')
                    for k, v in out['args'].items()
                }
            return out
        if 'call' in value:
            out = {k: v for k, v in value.items() if k != 'call'}
            out['@call'] = value['call']
            if isinstance(out.get('args'), dict):
                out['args'] = {
                    k: normalize_dynamic_value(v, errors, context=f'{context}.args.{k}')
                    for k, v in out['args'].items()
                }
            return out
        for lit_key in ('literalString', 'literalNumber', 'literalBoolean', 'literalArray'):
            if lit_key in value:
                return value[lit_key]
        return {k: normalize_dynamic_value(v, errors, context=f'{context}.{k}') for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_dynamic_value(item, errors, context=f'{context}[]') for item in value]
    return value


def validate_check_condition(
    cond: Any,
    errors: list[str],
    *,
    context: str,
    max_regex_len: int = MAX_REGEX_LEN,
) -> None:
    """Validate check rule conditions including regex ReDoS complexity guards."""
    if not isinstance(cond, Mapping):
        return
    call_name = cond.get('@call') or cond.get('call')
    args = cond.get('args') if isinstance(cond.get('args'), Mapping) else {}
    if call_name == 'regex':
        pattern = args.get('pattern')
        if not isinstance(pattern, str) or len(pattern) > max_regex_len:
            errors.append(f'{context}: regex pattern must be a string <= {max_regex_len} chars')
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
            validate_check_condition(value, errors, context=context, max_regex_len=max_regex_len)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    validate_check_condition(item, errors, context=context, max_regex_len=max_regex_len)


def normalize_checks(
    checks: Any,
    errors: list[str],
    *,
    context: str,
    max_regex_len: int = MAX_REGEX_LEN,
) -> list[dict[str, Any]]:
    """Normalize and validate @checks rules on a component."""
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
            norm_rule['condition'] = normalize_dynamic_value(cond, errors, context=f'{context}[{idx}].condition')
            validate_check_condition(
                norm_rule['condition'],
                errors,
                context=f'{context}[{idx}]',
                max_regex_len=max_regex_len,
            )
        out.append(norm_rule)
    return out


def decode_v08_contents(contents: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Decode legacy v0.8 valueMap/valueString entries into a plain data model dict."""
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
            result[key] = decode_v08_contents(entry['valueMap'])
        elif 'value' in entry:
            result[key] = entry['value']
    return result


def collect_child_refs(comp: Mapping[str, Any]) -> list[str]:
    """Collect all child component IDs referenced by a canonical A2UI component."""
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


def validate_component_graph(
    components: Sequence[Mapping[str, Any]],
    errors: list[str],
    *,
    require_root: bool,
    max_components: int = MAX_COMPONENTS,
    max_depth: int = MAX_DEPTH,
) -> None:
    """Validate component count, root presence, dangling references, depth, and cycles."""
    if len(components) > max_components:
        errors.append(f'Component count {len(components)} exceeds max {max_components}')
        return
    by_id = {str(c['id']): c for c in components if 'id' in c}
    if require_root and 'root' not in by_id:
        errors.append('createSurface requires a component with id="root"')
        return

    for cid, comp in by_id.items():
        for ref in collect_child_refs(comp):
            if require_root and ref not in by_id:
                errors.append(f'Component {cid!r} references missing child id {ref!r}')

    if 'root' not in by_id:
        return

    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node_id: str, depth: int) -> None:
        if depth > max_depth:
            errors.append(f'Component tree exceeds max depth {max_depth} at {node_id!r}')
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
        for child_id in collect_child_refs(comp):
            _dfs(child_id, depth + 1)
        visiting.remove(node_id)
        visited.add(node_id)

    _dfs('root', 1)


def validate_data_model_keys(obj: Mapping[str, Any], errors: list[str], *, context: str) -> None:
    """Recursively reject prototype-pollution keys inside data model mappings."""
    for key, val in obj.items():
        if key in _FORBIDDEN_POINTER_SEGMENTS:
            errors.append(f'{context}: forbidden key {key!r}')
        if isinstance(val, Mapping):
            validate_data_model_keys(val, errors, context=f'{context}.{key}')
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, Mapping):
                    validate_data_model_keys(item, errors, context=f'{context}.{key}[{idx}]')
