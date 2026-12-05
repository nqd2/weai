from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SubagentDepthError(RuntimeError):
    """Raised when spawning a child subagent would exceed the allowed max_depth."""


class SubagentBudgetError(RuntimeError):
    """Raised when a subagent exceeds its per-subagent step or token budget."""


class SubagentsConfig(BaseModel):
    """Strict configuration schema for SubagentsPlugin."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    max_depth: int = Field(default=3, ge=0, le=16)
    max_concurrent: int = Field(default=4, ge=1, le=64)
    default_timeout_s: float = Field(default=300.0, gt=0.0)
    default_step_budget: int = Field(default=15, ge=1, le=200)
    default_token_budget: int = Field(default=32_000, ge=1)
    stripped_tools: tuple[str, ...] = ()
    default_model: str = 'gpt-4o-mini'

    @model_validator(mode='before')
    @classmethod
    def _coerce_none(cls, data: Any) -> Any:
        return {} if data is None else data


def _resolve_config(config: Any) -> SubagentsConfig:
    if config is None:
        return SubagentsConfig()
    if isinstance(config, SubagentsConfig):
        return config
    if isinstance(config, Mapping):
        return SubagentsConfig.model_validate(dict(config))
    raise TypeError(f'Unsupported SubagentsPlugin config: {type(config).__name__}')
