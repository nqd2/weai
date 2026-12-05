"""Pydantic schemas, dataclasses, errors, and configuration for Creator Mode."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.config.registry import ConfigRegistry
from harness.config.schema import PluginEntry, ResolvedConfig

_NAME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
_SKILL_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')


class CreatorModeError(RuntimeError):
    """Base error raised by CreatorModePlugin."""


class UnsafePluginError(CreatorModeError, PermissionError):
    """Raised when a Tier 2 candidate Python plugin fails static AST/import safety checks."""


class DeclarativeProfilePatchSchema(BaseModel):
    """Strict schema for Tier 1 hot-reloadable profile patches."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(default='creator-patch', min_length=1)
    layer: Literal['user_patch', 'runtime_overlay'] = 'user_patch'
    plugins: list[PluginEntry] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    allow_code_plugins: bool | None = None
    target_scope: Literal['user', 'session', 'current'] = 'session'


class DeclarativeSkillSchema(BaseModel):
    """Strict schema for Tier 1 hot-reloadable SKILL.md skill creation."""

    model_config = ConfigDict(extra='forbid')

    skill_id: str = Field(min_length=1, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    version: str | None = None
    permissions: list[str] = Field(default_factory=list)
    resources: dict[str, str] = Field(default_factory=dict)
    write_to_disk: bool = True


class ProposePythonPluginSchema(BaseModel):
    """Strict schema for Tier 2 candidate Python plugin proposal."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
    code: str = Field(min_length=1)


class LoadPythonPluginSchema(BaseModel):
    """Strict schema for Tier 2 Python plugin loading."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
    entry_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    target_scope: Literal['user', 'session', 'current'] = 'session'


@dataclass(frozen=True, slots=True)
class StaticSafetyReport:
    """Result of static AST and import safety analysis on a candidate Python plugin."""

    safe: bool
    violations: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PythonPluginProposal:
    """Result of proposing a Tier 2 candidate Python plugin."""

    proposal_id: str
    name: str
    path: Path
    sha256: str
    diff: str
    safety: StaticSafetyReport
    mutates: bool = True
    requires_approval: bool = True


@dataclass(frozen=True, slots=True)
class CreatorModeConfig:
    """Configuration for CreatorModePlugin."""

    allow_code_plugins: bool = False
    workspace_root: str | Path = '.'
    plugins_dir: str = '.harness/plugins'
    skills_dir: str = '.harness/skills'
    resolved_config: ResolvedConfig | None = None
    config_registry: ConfigRegistry | None = None


def resolve_config(config: Any) -> CreatorModeConfig:
    """Normalize raw plugin config into a CreatorModeConfig instance."""
    if config is None:
        return CreatorModeConfig()
    if isinstance(config, CreatorModeConfig):
        return config
    if isinstance(config, Mapping):
        return CreatorModeConfig(
            allow_code_plugins=bool(config.get('allow_code_plugins', False)),
            workspace_root=config.get('workspace_root', '.'),
            plugins_dir=str(config.get('plugins_dir', '.harness/plugins')),
            skills_dir=str(config.get('skills_dir', '.harness/skills')),
            resolved_config=config.get('resolved_config'),
            config_registry=config.get('config_registry'),
        )
    raise TypeError(f'Unsupported CreatorModePlugin config: {type(config).__name__}')
