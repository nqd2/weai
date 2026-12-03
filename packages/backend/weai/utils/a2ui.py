"""WeAI A2UI v1.0 helpers wrapping the shared harness A2UI compiler and validator."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from harness.plugins.a2ui.catalog import A2UI_PROMPT_GUIDANCE, A2UI_PROTOCOL_VERSION
from harness.plugins.a2ui.compiler import CompiledA2UISurface, compile_and_validate_a2ui
from harness.plugins.a2ui.validators import A2UIValidationError
from weai.utils.json_codec import JSONCodec

A2UI_SUMMARY_KEY = '__weai_a2ui_summary__'
A2UI_EMBED_KEY = '__weai_a2ui_embed__'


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
    'compile_and_validate_a2ui',
    'split_a2ui_tool_result',
]
