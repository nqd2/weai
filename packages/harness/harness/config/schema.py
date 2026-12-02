"""Strict Pydantic v2 schemas for layered harness configuration."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ExecutionMode = Literal['read-only', 'workspace-write', 'full']
LayerKind = Literal['base_bundle', 'profile', 'user_patch', 'runtime_overlay']


def _ensure_unique_entry_ids(entries: list[PluginEntry]) -> None:
    seen: set[str] = set()
    for entry in entries:
        if entry.entry_id in seen:
            raise ValueError(f'Duplicate plugin entry_id {entry.entry_id!r} within a single config layer')
        seen.add(entry.entry_id)


class PluginEntry(BaseModel):
    """Single declarative plugin mount entry identified by ``entry_id``."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    entry_id: str = Field(min_length=1)
    plugin: str = Field(min_length=1)
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class ProfileSpec(BaseModel):
    """Named profile definition (base bundle or environment profile)."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    name: str = Field(min_length=1)
    description: str = ''
    execution_mode: ExecutionMode = 'read-only'
    allow_code_plugins: bool = False
    plugins: list[PluginEntry] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def _check_unique_entries(self) -> ProfileSpec:
        _ensure_unique_entry_ids(self.plugins)
        return self


class PatchLayer(BaseModel):
    """Overlay layer whose plugin entries replace earlier entries by ``entry_id``."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    layer: LayerKind = 'user_patch'
    name: str = ''
    description: str | None = None
    execution_mode: ExecutionMode | None = None
    allow_code_plugins: bool | None = None
    plugins: list[PluginEntry] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def _check_unique_entries(self) -> PatchLayer:
        _ensure_unique_entry_ids(self.plugins)
        return self


class ResolvedConfig(BaseModel):
    """Final validated configuration produced from the 4 ordered config layers."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    profile_name: str = Field(min_length=1)
    execution_mode: ExecutionMode
    allow_code_plugins: bool
    plugins: tuple[PluginEntry, ...] = ()
    settings: dict[str, Any] = Field(default_factory=dict)
    layers_applied: tuple[str, ...] = ()

    def enabled_plugins(self) -> tuple[PluginEntry, ...]:
        """Return only enabled plugin entries in resolved mount order."""
        return tuple(entry for entry in self.plugins if entry.enabled)

    def get_entry(self, entry_id: str) -> PluginEntry | None:
        """Look up a resolved plugin entry by ``entry_id``."""
        for entry in self.plugins:
            if entry.entry_id == entry_id:
                return entry
        return None
