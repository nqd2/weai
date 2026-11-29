"""Codex-inspired JSON Schema compaction and tool description bounding.

Shrinks oversized tool parameter schemas in progressive passes (preserving the
top-level argument surface) and bounds unusually long tool descriptions (such as
multi-operation REST reference manuals) with an index of omitted operations and
optional durable artifact spillover for ``read_agent_artifact``.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from weai.utils.json_codec import JSONCodec

DEFAULT_COMPACT_TOOL_SCHEMA_BYTES = 5_000
MAX_COMPACT_TOOL_SCHEMA_DEPTH = 3
MAX_SEARCH_TOOL_DESCRIPTION_CHARS = 4_000
MAX_SEARCH_TOOLS_RESPONSE_CHARS = 14_000
MAX_SUMMARY_TOOL_DESCRIPTION_CHARS = 240
MAX_OMITTED_OPERATION_HEADINGS = 60

_DEFINITION_TABLE_KEYS = ('$defs', 'definitions')
_COMPOSITION_KEYS = ('anyOf', 'oneOf', 'allOf')
_SCHEMA_CHILD_KEYS = ('items', 'additionalProperties', 'properties', 'anyOf', 'oneOf', 'allOf', 'not')
_LOCAL_DEF_REF_RE = re.compile(r'^#/(?:\$defs|definitions)/.+')
_BULLET_OP_RE = re.compile(r'^\s*[-*]\s+`([A-Za-z_][A-Za-z0-9_.:/-]{1,80})`')
_HEADING_RE = re.compile(r'^\s*#{1,6}\s+(.{2,80}?)\s*$')


def _compact_schema_bytes(value: Any) -> int:
    return len(JSONCodec.dumps(value, ensure_ascii=False).encode('utf-8'))


def _for_each_schema_child(
    mapping: dict[str, Any],
    *,
    include_definitions: bool,
    visit,
) -> None:
    if isinstance(mapping.get('properties'), dict):
        for child in mapping['properties'].values():
            visit(child)
    if isinstance(mapping.get('patternProperties'), dict):
        for child in mapping['patternProperties'].values():
            visit(child)
    if 'items' in mapping:
        visit(mapping['items'])
    if isinstance(mapping.get('prefixItems'), list):
        for child in mapping['prefixItems']:
            visit(child)
    if isinstance(mapping.get('additionalProperties'), dict):
        visit(mapping['additionalProperties'])
    for key in _COMPOSITION_KEYS:
        if isinstance(mapping.get(key), list):
            for child in mapping[key]:
                visit(child)
    if isinstance(mapping.get('not'), dict):
        visit(mapping['not'])
    if include_definitions:
        for def_key in _DEFINITION_TABLE_KEYS:
            if isinstance(mapping.get(def_key), dict):
                for child in mapping[def_key].values():
                    visit(child)


def _strip_schema_descriptions(value: Any) -> None:
    if isinstance(value, list):
        for item in value:
            _strip_schema_descriptions(item)
        return
    if not isinstance(value, dict):
        return
    value.pop('description', None)
    _for_each_schema_child(value, include_definitions=True, visit=_strip_schema_descriptions)


def _rewrite_local_definition_refs(value: Any) -> None:
    if isinstance(value, list):
        for item in value:
            _rewrite_local_definition_refs(item)
        return
    if not isinstance(value, dict):
        return
    ref = value.get('$ref')
    if isinstance(ref, str) and _LOCAL_DEF_REF_RE.match(ref):
        value.clear()
        return
    _for_each_schema_child(value, include_definitions=False, visit=_rewrite_local_definition_refs)


def _drop_schema_definitions(value: Any) -> None:
    _rewrite_local_definition_refs(value)
    if isinstance(value, dict):
        for def_key in _DEFINITION_TABLE_KEYS:
            value.pop(def_key, None)


def _is_complex_schema_object(mapping: dict[str, Any]) -> bool:
    if '$ref' in mapping or 'properties' in mapping or 'additionalProperties' in mapping:
        return True
    return any(key in mapping for key in _SCHEMA_CHILD_KEYS)


def _collapse_deep_schema_objects(value: Any, depth: int = 0) -> None:
    if isinstance(value, list):
        for item in value:
            _collapse_deep_schema_objects(item, depth)
        return
    if not isinstance(value, dict):
        return
    if depth >= MAX_COMPACT_TOOL_SCHEMA_DEPTH and _is_complex_schema_object(value):
        value.clear()
        return
    _for_each_schema_child(
        value,
        include_definitions=False,
        visit=lambda child: _collapse_deep_schema_objects(child, depth + 1),
    )


def _prune_schema_compositions(value: Any) -> None:
    if isinstance(value, list):
        for item in value:
            _prune_schema_compositions(item)
        return
    if not isinstance(value, dict):
        return
    if any(key in value for key in _COMPOSITION_KEYS):
        value.clear()
        return
    _for_each_schema_child(value, include_definitions=False, visit=_prune_schema_compositions)


_COMPACTION_PASSES = (
    _strip_schema_descriptions,
    _drop_schema_definitions,
    _collapse_deep_schema_objects,
    _prune_schema_compositions,
)


def compact_json_schema(
    schema: dict[str, Any] | None,
    *,
    max_bytes: int = DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
) -> dict[str, Any]:
    """Return a deep-copied JSON Schema compacted with Codex's 4 progressive passes when over ``max_bytes``."""
    if not isinstance(schema, dict):
        return {'type': 'object', 'properties': {}}
    candidate = copy.deepcopy(schema)
    if max_bytes <= 0 or _compact_schema_bytes(candidate) <= max_bytes:
        return candidate
    for compaction_pass in _COMPACTION_PASSES:
        compaction_pass(candidate)
        if _compact_schema_bytes(candidate) <= max_bytes:
            break
    return candidate


def extract_operation_headings(text: str, *, limit: int = MAX_OMITTED_OPERATION_HEADINGS) -> list[str]:
    """Extract unique bullet-code operation names or Markdown headings from an omitted description tail."""
    headings: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        match = _BULLET_OP_RE.match(line) or _HEADING_RE.match(line)
        if not match:
            continue
        label = ' '.join(match.group(1).strip('`*: ').split())
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        headings.append(label)
        if len(headings) >= limit:
            break
    return headings


def compact_tool_description(
    description: str | None,
    *,
    max_chars: int = MAX_SEARCH_TOOL_DESCRIPTION_CHARS,
    artifact_id: str | None = None,
) -> tuple[str, bool]:
    """Bound an oversized tool description while preserving an index of omitted operations and artifact ref."""
    raw = str(description or '')
    if max_chars <= 0 or len(raw) <= max_chars:
        return raw, False

    cut_at = raw.rfind('\n', 0, max_chars)
    if cut_at < int(max_chars * 0.6):
        cut_at = max_chars
    head = raw[:cut_at].rstrip()
    tail = raw[cut_at:]

    footer_lines: list[str] = []
    omitted_headings = extract_operation_headings(tail)
    if omitted_headings:
        footer_lines.append('Remaining operations/sections: ' + ', '.join(omitted_headings))

    if artifact_id:
        footer_lines.append(
            f'[Description truncated from {len(raw)} chars; full reference saved as '
            f'artifact_id={artifact_id}. Call read_agent_artifact if you need details for an unlisted operation.]'
        )
    else:
        footer_lines.append(f'[Description truncated from {len(raw)} chars.]')

    return head + '\n\n' + '\n'.join(footer_lines), True


def summarize_tool_spec(spec: dict[str, Any], *, artifact_id: str | None = None) -> dict[str, Any]:
    """Return a compact fallback tool spec when remaining search_tools budget is tight."""
    name = str(spec.get('name') or '')
    raw_desc = str(spec.get('description') or '').strip()
    first_line = next((line.strip() for line in raw_desc.splitlines() if line.strip()), '')
    if len(first_line) > MAX_SUMMARY_TOOL_DESCRIPTION_CHARS:
        first_line = first_line[: MAX_SUMMARY_TOOL_DESCRIPTION_CHARS - 1].rstrip() + '…'
    detail_hint = f'[Compact summary; call search_tools("{name}")'
    if artifact_id:
        detail_hint += f' or read_agent_artifact(artifact_id="{artifact_id}")'
    detail_hint += ' for full details.]'
    summary_desc = f'{first_line} {detail_hint}'.strip() if first_line else detail_hint

    params = spec.get('parameters') if isinstance(spec.get('parameters'), dict) else {}
    props = params.get('properties') if isinstance(params.get('properties'), dict) else {}
    compact_params: dict[str, Any] = {
        'type': params.get('type') or 'object',
        'properties': {
            str(key): {'type': val.get('type')} if isinstance(val, dict) and val.get('type') else {}
            for key, val in props.items()
        },
    }
    if isinstance(params.get('required'), list):
        compact_params['required'] = list(params['required'])
    return {
        'name': name,
        'description': summary_desc,
        'parameters': compact_params,
        'compact_summary': True,
    }


def extract_schema_property_names(schema: Any, *, max_depth: int = 4) -> list[str]:
    """Collect nested property names from a JSON Schema for BM25 indexing (mirrors Codex's schema search text)."""
    names: list[str] = []
    seen: set[str] = set()

    def _walk(node: Any, depth: int) -> None:
        if depth > max_depth:
            return
        if isinstance(node, list):
            for item in node:
                _walk(item, depth)
            return
        if not isinstance(node, dict):
            return
        props = node.get('properties')
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                key = str(prop_name)
                if key not in seen:
                    seen.add(key)
                    names.append(key)
                _walk(prop_schema, depth + 1)
        if 'items' in node:
            _walk(node['items'], depth + 1)
        for comp in _COMPOSITION_KEYS:
            if isinstance(node.get(comp), list):
                for variant in node[comp]:
                    _walk(variant, depth + 1)

    _walk(schema, 0)
    return names
