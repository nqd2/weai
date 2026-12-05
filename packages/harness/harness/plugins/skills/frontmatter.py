from __future__ import annotations

import re
from typing import Any

_FRONTMATTER_RE = re.compile(r'\A\ufeff?\s*---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)', re.DOTALL)


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ''
    if text[0] in ('"', "'") and text[-1:] == text[0] and len(text) >= 2:
        return text[1:-1]
    lowered = text.lower()
    if lowered == 'true':
        return True
    if lowered == 'false':
        return False
    if lowered in ('null', 'none', '~'):
        return None
    if text.startswith('[') and text.endswith(']'):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(',') if part.strip()]
    if re.fullmatch(r'-?\d+', text):
        return int(text)
    if re.fullmatch(r'-?\d+\.\d+', text):
        return float(text)
    return text


def _split_kv(line: str) -> tuple[str, str]:
    if ':' not in line:
        raise ValueError(f'Invalid frontmatter line (missing colon): {line!r}')
    key, value = line.split(':', 1)
    clean_key = _strip_quotes(key.strip())
    if not clean_key:
        raise ValueError(f'Empty frontmatter key in line: {line!r}')
    return clean_key, value.strip()


def _collect_nested_block(
    lines: list[str],
    start_idx: int,
    parent_indent: int,
) -> tuple[Any, int]:
    idx = start_idx
    items: list[Any] = []
    mapping: dict[str, Any] = {}
    mode: str | None = None

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            idx += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(' '))
        if indent <= parent_indent:
            break
        if stripped.startswith('- '):
            mode = mode or 'list'
            items.append(_parse_scalar(stripped[2:]))
            idx += 1
            continue
        mode = mode or 'dict'
        sub_key, sub_val = _split_kv(stripped)
        mapping[sub_key] = _parse_scalar(sub_val) if sub_val else ''
        idx += 1

    if mode == 'list':
        return items, idx
    if mode == 'dict':
        return mapping, idx
    return '', idx


def parse_frontmatter(markdown_text: str) -> tuple[dict[str, Any], str]:
    """Safely parse YAML-like or key-value frontmatter from SKILL.md without PyYAML."""
    match = _FRONTMATTER_RE.match(markdown_text)
    if match is None:
        return {}, markdown_text.strip()

    raw_header = match.group(1)
    body = markdown_text[match.end() :].strip()
    lines = raw_header.splitlines()
    data: dict[str, Any] = {}
    idx = 0

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            idx += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(' '))
        key, value_part = _split_kv(stripped)
        if value_part in ('|', '>'):
            block_lines: list[str] = []
            idx += 1
            while idx < len(lines):
                nxt = lines[idx]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip(' '))) <= indent:
                    break
                block_lines.append(nxt.strip())
                idx += 1
            joiner = '\n' if value_part == '|' else ' '
            data[key] = joiner.join(block_lines).strip()
            continue
        if value_part == '':
            nested, idx = _collect_nested_block(lines, idx + 1, indent)
            data[key] = nested
            continue
        data[key] = _parse_scalar(value_part)
        idx += 1

    return data, body
