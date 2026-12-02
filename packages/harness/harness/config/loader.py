"""Stdlib TOML/JSON loader and 4-layer config resolver with full-block replacement."""

from __future__ import annotations

import copy
import json
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.config.schema import (
    ExecutionMode,
    LayerKind,
    PatchLayer,
    PluginEntry,
    ProfileSpec,
    ResolvedConfig,
)

PROFILES_DIR = Path(__file__).resolve().parent / 'profiles'


def load_raw_mapping(path: Path) -> dict[str, Any]:
    """Load a TOML or JSON config file into a plain dictionary."""
    suffix = path.suffix.lower()
    if suffix == '.toml':
        with path.open('rb') as handle:
            data = tomllib.load(handle)
    elif suffix == '.json':
        with path.open('r', encoding='utf-8') as handle:
            data = json.load(handle)
    else:
        raise ValueError(f'Unsupported config file format {path.suffix!r}; expected .toml or .json')
    if not isinstance(data, dict):
        raise ValueError(f'Config root in {path} must be a mapping/table')
    return data


def _resolve_profile_path(name_or_path: str) -> Path:
    candidate = Path(name_or_path)
    if candidate.suffix.lower() in {'.toml', '.json'} or candidate.exists():
        return candidate
    builtin = PROFILES_DIR / f'{name_or_path}.toml'
    if builtin.exists():
        return builtin
    raise FileNotFoundError(f'Built-in profile not found: {name_or_path!r}')


def load_profile(source: str | Path | Mapping[str, Any] | ProfileSpec) -> ProfileSpec:
    """Load and strictly validate a ProfileSpec from a name, path, mapping, or model."""
    if isinstance(source, ProfileSpec):
        return source
    if isinstance(source, Mapping):
        return ProfileSpec.model_validate(dict(source))
    path = _resolve_profile_path(source) if isinstance(source, str) else source
    return ProfileSpec.model_validate(load_raw_mapping(path))


def load_patch_layer(
    source: Path | Mapping[str, Any] | PatchLayer,
    *,
    default_layer: LayerKind = 'user_patch',
) -> PatchLayer:
    """Load and strictly validate a PatchLayer from a path, mapping, or model."""
    if isinstance(source, PatchLayer):
        return source
    raw = load_raw_mapping(source) if isinstance(source, Path) else dict(source)
    if 'layer' not in raw:
        raw['layer'] = default_layer
    return PatchLayer.model_validate(raw)


def _apply_layer(
    *,
    entries: dict[str, PluginEntry],
    settings: dict[str, Any],
    layers_applied: list[str],
    layer: ProfileSpec | PatchLayer,
    profile_name: str,
    execution_mode: ExecutionMode,
    allow_code_plugins: bool,
) -> tuple[str, ExecutionMode, bool]:
    # Full-block replacement per entry_id (never deep-merge plugin configs).
    for entry in layer.plugins:
        entries[entry.entry_id] = PluginEntry.model_validate(entry.model_dump())

    for key, value in layer.settings.items():
        settings[key] = copy.deepcopy(value)

    if isinstance(layer, ProfileSpec):
        layers_applied.append(f'profile:{layer.name}')
        return layer.name, layer.execution_mode, layer.allow_code_plugins

    label = layer.name or layer.layer
    layers_applied.append(f'{layer.layer}:{label}')
    next_mode = layer.execution_mode if layer.execution_mode is not None else execution_mode
    next_code = layer.allow_code_plugins if layer.allow_code_plugins is not None else allow_code_plugins
    return profile_name, next_mode, next_code


def resolve_config(layers: Sequence[ProfileSpec | PatchLayer]) -> ResolvedConfig:
    """Resolve an ordered sequence of layers using full-block replacement per ``entry_id``."""
    if not layers:
        raise ValueError('At least one ProfileSpec or PatchLayer is required')

    entries: dict[str, PluginEntry] = {}
    settings: dict[str, Any] = {}
    layers_applied: list[str] = []
    profile_name = 'default'
    execution_mode: ExecutionMode = 'read-only'
    allow_code_plugins = False

    for layer in layers:
        profile_name, execution_mode, allow_code_plugins = _apply_layer(
            entries=entries,
            settings=settings,
            layers_applied=layers_applied,
            layer=layer,
            profile_name=profile_name,
            execution_mode=execution_mode,
            allow_code_plugins=allow_code_plugins,
        )

    return ResolvedConfig(
        profile_name=profile_name,
        execution_mode=execution_mode,
        allow_code_plugins=allow_code_plugins,
        plugins=tuple(entries.values()),
        settings=settings,
        layers_applied=tuple(layers_applied),
    )


def _coerce_layer(
    source: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any],
    *,
    default_layer: LayerKind,
) -> ProfileSpec | PatchLayer:
    if isinstance(source, (ProfileSpec, PatchLayer)):
        return source
    if isinstance(source, str):
        return load_profile(source)
    raw = load_raw_mapping(source) if isinstance(source, Path) else dict(source)
    if default_layer == 'profile' and 'layer' not in raw and 'name' in raw:
        return ProfileSpec.model_validate(raw)
    if 'layer' not in raw:
        raw['layer'] = default_layer
    return PatchLayer.model_validate(raw)


def resolve_4_layers(
    *,
    base_bundle: ProfileSpec | PatchLayer | Path | Mapping[str, Any] | None = None,
    profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = None,
    user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
) -> ResolvedConfig:
    """Resolve Base Bundle -> Profile -> User/Workspace Patch -> Runtime Overlay."""
    ordered: list[ProfileSpec | PatchLayer] = []
    if base_bundle is not None:
        ordered.append(_coerce_layer(base_bundle, default_layer='base_bundle'))
    if profile is not None:
        ordered.append(_coerce_layer(profile, default_layer='profile'))
    if user_patch is not None:
        ordered.append(load_patch_layer(user_patch, default_layer='user_patch'))
    if runtime_overlay is not None:
        ordered.append(load_patch_layer(runtime_overlay, default_layer='runtime_overlay'))
    return resolve_config(ordered)
