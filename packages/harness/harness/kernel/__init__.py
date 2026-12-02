"""Cordis-inspired microkernel primitives for the agent harness."""

from harness.kernel.context import Context
from harness.kernel.events import EventBus
from harness.kernel.scope import EffectScope, ForkScope
from harness.kernel.service import (
    KernelError,
    Plugin,
    PluginMeta,
    PluginMountError,
    ScopeDisposedError,
    ServiceKey,
    ServiceNotFoundError,
    extract_plugin_meta,
)

__all__ = [
    'Context',
    'EffectScope',
    'EventBus',
    'ForkScope',
    'KernelError',
    'Plugin',
    'PluginMeta',
    'PluginMountError',
    'ScopeDisposedError',
    'ServiceKey',
    'ServiceNotFoundError',
    'extract_plugin_meta',
]
