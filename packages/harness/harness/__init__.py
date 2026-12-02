"""mini-hermes-harness: plugin-first agent harness microkernel."""

from harness.kernel import (
    Context,
    EffectScope,
    EventBus,
    ForkScope,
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

__version__ = '0.1.0'
