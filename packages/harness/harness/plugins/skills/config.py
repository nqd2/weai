from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from harness.seams.skills import SkillSpec

_DEFAULT_MAX_RESOURCE_BYTES = 256 * 1024


SkillExecutorFn = Callable[[SkillSpec, Mapping[str, Any], str, Path | None], Awaitable[Any] | Any]


class SkillsConfigSchema(BaseModel):
    """Strict Pydantic schema for SkillsPlugin configuration."""

    model_config = ConfigDict(extra='forbid', arbitrary_types_allowed=True)

    roots: tuple[str, ...] = ()
    workspace_root: str | None = None
    include_prompt_catalog: bool = True
    register_load_tool: bool = True
    prompt_priority: int = 40
    max_resource_bytes: int = Field(default=_DEFAULT_MAX_RESOURCE_BYTES, ge=1024)


@dataclass(frozen=True, slots=True)
class SkillsConfig:
    """Runtime configuration for SkillsPlugin."""

    roots: tuple[str | Path, ...] = ()
    workspace_root: str | Path | None = None
    include_prompt_catalog: bool = True
    register_load_tool: bool = True
    prompt_priority: int = 40
    max_resource_bytes: int = _DEFAULT_MAX_RESOURCE_BYTES
    executor: SkillExecutorFn | None = None


def _resolve_config(config: Any) -> SkillsConfig:
    if config is None:
        return SkillsConfig()
    if isinstance(config, SkillsConfig):
        return config
    if isinstance(config, SkillsConfigSchema):
        return SkillsConfig(
            roots=config.roots,
            workspace_root=config.workspace_root,
            include_prompt_catalog=config.include_prompt_catalog,
            register_load_tool=config.register_load_tool,
            prompt_priority=config.prompt_priority,
            max_resource_bytes=config.max_resource_bytes,
        )
    if isinstance(config, Mapping):
        raw_roots = config.get('roots', config.get('skill_roots', ()))
        roots = tuple(raw_roots) if not isinstance(raw_roots, (str, Path)) else (raw_roots,)
        return SkillsConfig(
            roots=roots,
            workspace_root=config.get('workspace_root'),
            include_prompt_catalog=bool(config.get('include_prompt_catalog', True)),
            register_load_tool=bool(config.get('register_load_tool', True)),
            prompt_priority=int(config.get('prompt_priority', 40)),
            max_resource_bytes=int(config.get('max_resource_bytes', _DEFAULT_MAX_RESOURCE_BYTES)),
            executor=config.get('executor'),
        )
    raise TypeError(f'Unsupported SkillsPlugin config: {type(config).__name__}')
