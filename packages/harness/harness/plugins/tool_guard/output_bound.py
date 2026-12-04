"""Tool output formatting and artifact-backed character budget bounding."""

from __future__ import annotations

import json
from typing import Any

from harness.seams.artifacts import ArtifactService
from harness.seams.types import ArtifactRef, ToolResultBlock


def format_tool_output(raw_result: Any) -> tuple[str, bool, ArtifactRef | None]:
    """Normalize a raw tool return value into (text, is_error, existing_artifact_ref)."""
    if isinstance(raw_result, ToolResultBlock):
        if isinstance(raw_result.content, str):
            return raw_result.content, raw_result.is_error, raw_result.artifact_ref
        encoded = json.dumps(raw_result.content, ensure_ascii=False, default=str)
        return encoded, raw_result.is_error, raw_result.artifact_ref
    if isinstance(raw_result, str):
        return raw_result, False, None
    return json.dumps(raw_result, ensure_ascii=False, default=str), False, None


def build_bounded_excerpt(text: str, budget_chars: int, artifact_id: str | None) -> str:
    """Truncate text to budget_chars while preserving head/tail and read_artifact pointer."""
    if len(text) <= budget_chars:
        return text
    pointer = (
        f"\n... [truncated; full output stored in artifact_id={artifact_id}; "
        f"call read_artifact(artifact_id='{artifact_id}', offset=0, limit=24000)] ...\n"
        if artifact_id
        else '\n... [truncated to remaining output budget] ...\n'
    )
    if budget_chars <= len(pointer) + 16:
        if artifact_id:
            compact = f'[truncated; artifact_id={artifact_id}; use read_artifact]'
            return compact[:budget_chars]
        return text[:budget_chars]
    available = budget_chars - len(pointer)
    head_len = (available * 2) // 3
    tail_len = available - head_len
    suffix = text[-tail_len:] if tail_len > 0 else ''
    return f'{text[:head_len]}{pointer}{suffix}'


async def bound_output(
    *,
    artifacts: ArtifactService | None,
    max_output_chars: int,
    text: str,
    existing_ref: ArtifactRef | None,
    owner_id: str,
    remaining_budget_chars: int,
) -> tuple[str, ArtifactRef | None]:
    """Persist oversized tool output to ArtifactService and return a bounded excerpt."""
    budget = max(64, min(max_output_chars, remaining_budget_chars))
    if len(text) <= budget:
        return text, existing_ref
    artifact_ref = existing_ref
    if artifact_ref is None and artifacts is not None:
        artifact_ref = await artifacts.put_bytes(
            text.encode('utf-8'),
            owner_id=owner_id,
            content_type='text/plain; charset=utf-8',
        )
    bounded = build_bounded_excerpt(text, budget, artifact_ref.artifact_id if artifact_ref else None)
    return bounded, artifact_ref
