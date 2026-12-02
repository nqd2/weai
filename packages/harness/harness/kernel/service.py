"""Typed service descriptors and plugin protocol for the harness microkernel."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar, runtime_checkable

if TYPE_CHECKING:
    from harness.kernel.context import Context

T = TypeVar('T')


class KernelError(Exception):
    """Base error for microkernel failures."""


class ServiceNotFoundError(KernelError, KeyError):
    """Raised when a required ServiceKey is not registered in the context hierarchy."""

    def __init__(self, key: ServiceKey[Any]) -> None:
        self.key = key
        super().__init__(f'Service not found: {key.name!r}')


class ScopeDisposedError(KernelError, RuntimeError):
    """Raised when registering effects or listeners onto an already-disposed scope."""


class PluginMountError(KernelError):
    """Raised when a plugin fails config validation, mounting, or live update."""


@dataclass(frozen=True, slots=True)
class ServiceKey(Generic[T]):
    """Typed capability descriptor used to provide and inject services on a Context."""

    name: str
    interface: type[T] | None = field(default=None, compare=False, repr=False)

    def __repr__(self) -> str:
        return f'ServiceKey({self.name!r})'


@runtime_checkable
class Plugin(Protocol):
    """Protocol implemented by every plugin mounted onto the harness Context."""

    name: str
    inject: Sequence[ServiceKey[Any]]
    optional: Sequence[ServiceKey[Any]]
    config_schema: type[Any] | None

    def apply(self, ctx: Context, config: Any) -> Awaitable[None] | None:
        """Register services, event listeners, and effects onto ctx."""
        ...


@dataclass(frozen=True, slots=True)
class PluginMeta:
    """Normalized plugin metadata extracted from a Plugin object or callable."""

    name: str
    inject: tuple[ServiceKey[Any], ...] = ()
    optional: tuple[ServiceKey[Any], ...] = ()
    config_schema: type[Any] | None = None
    version: str = '0.1.0'
    description: str = ''


def extract_plugin_meta(plugin: Plugin | Callable[..., Any]) -> PluginMeta:
    """Extract normalized PluginMeta from a Plugin instance or function plugin."""
    raw_name = getattr(plugin, 'name', None) or getattr(plugin, '__name__', None)
    if not isinstance(raw_name, str) or not raw_name.strip():
        raw_name = type(plugin).__name__
    raw_inject = tuple(getattr(plugin, 'inject', ()) or ())
    raw_optional = tuple(getattr(plugin, 'optional', ()) or ())
    config_schema = getattr(plugin, 'config_schema', None)
    version = str(getattr(plugin, 'version', '0.1.0') or '0.1.0')
    description = str(getattr(plugin, 'description', '') or '')
    return PluginMeta(
        name=raw_name,
        inject=raw_inject,
        optional=raw_optional,
        config_schema=config_schema,
        version=version,
        description=description,
    )
