"""Layered configuration schema, TOML/JSON loader, and plugin registry."""

from harness.config.loader import (
    PROFILES_DIR,
    load_patch_layer,
    load_profile,
    load_raw_mapping,
    resolve_4_layers,
    resolve_config,
)
from harness.config.registry import ConfigRegistry, ConfigRegistryError, PluginFactory
from harness.config.schema import (
    ExecutionMode,
    LayerKind,
    PatchLayer,
    PluginEntry,
    ProfileSpec,
    ResolvedConfig,
)

__all__ = [
    'PROFILES_DIR',
    'ConfigRegistry',
    'ConfigRegistryError',
    'ExecutionMode',
    'LayerKind',
    'PatchLayer',
    'PluginEntry',
    'PluginFactory',
    'ProfileSpec',
    'ResolvedConfig',
    'load_patch_layer',
    'load_profile',
    'load_raw_mapping',
    'resolve_4_layers',
    'resolve_config',
]
