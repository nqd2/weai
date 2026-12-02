"""Plugin registry resolving and strictly validating ResolvedConfig before mount."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from harness.config.schema import PluginEntry, ResolvedConfig
from harness.kernel.service import Plugin, PluginMountError

if TYPE_CHECKING:
    from harness.kernel.context import Context
    from harness.kernel.scope import ForkScope

PluginFactory = Callable[[], Plugin] | Plugin


class ConfigRegistryError(PluginMountError, ValueError):
    """Raised when config resolution, policy, or schema validation fails before mount."""


@dataclass(frozen=True, slots=True)
class _RegisteredPlugin:
    name: str
    factory: PluginFactory
    is_code_plugin: bool = False


def _validate_entry_schema(plugin: Plugin, entry: PluginEntry) -> Any:
    schema = getattr(plugin, 'config_schema', None)
    if schema is None:
        return dict(entry.config)
    try:
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            return schema.model_validate(entry.config)
        if hasattr(schema, 'model_validate'):
            return schema.model_validate(entry.config)
        return schema(**entry.config)
    except Exception as exc:
        raise ConfigRegistryError(
            f'Config validation failed for entry {entry.entry_id!r} ({entry.plugin}): {exc}',
        ) from exc


class ConfigRegistry:
    """Maps plugin identifiers to Plugin factories and mounts validated configs."""

    def __init__(self) -> None:
        self._plugins: dict[str, _RegisteredPlugin] = {}

    def register(
        self,
        name: str,
        factory: PluginFactory,
        *,
        is_code_plugin: bool = False,
    ) -> None:
        """Register a plugin instance or zero-arg factory under ``name``."""
        if not name:
            raise ValueError('Plugin name must be non-empty')
        self._plugins[name] = _RegisteredPlugin(name=name, factory=factory, is_code_plugin=is_code_plugin)

    def unregister(self, name: str) -> bool:
        """Remove a plugin registration by ``name``."""
        return self._plugins.pop(name, None) is not None

    def has(self, name: str) -> bool:
        """Return whether ``name`` is registered."""
        return name in self._plugins

    def list_plugins(self) -> tuple[str, ...]:
        """Return all registered plugin names."""
        return tuple(self._plugins.keys())

    def instantiate(self, name: str) -> tuple[Plugin, bool]:
        """Instantiate a registered plugin and return ``(plugin, is_code_plugin)``."""
        reg = self._plugins.get(name)
        if reg is None:
            raise ConfigRegistryError(f'Unknown plugin {name!r}')
        plugin = reg.factory if isinstance(reg.factory, Plugin) else reg.factory()
        if not isinstance(plugin, Plugin):
            raise ConfigRegistryError(f'Registered factory for {name!r} did not produce a valid Plugin')
        return plugin, reg.is_code_plugin

    def validate_resolved(self, resolved: ResolvedConfig) -> list[tuple[PluginEntry, Plugin, Any]]:
        """Validate every enabled entry in ``resolved`` prior to mounting any plugin."""
        validated: list[tuple[PluginEntry, Plugin, Any]] = []
        for entry in resolved.enabled_plugins():
            plugin, is_code_plugin = self.instantiate(entry.plugin)
            if is_code_plugin and not resolved.allow_code_plugins:
                raise ConfigRegistryError(
                    f'Plugin {entry.plugin!r} (entry {entry.entry_id!r}) requires allow_code_plugins=true',
                )
            parsed_config = _validate_entry_schema(plugin, entry)
            validated.append((entry, plugin, parsed_config))
        return validated

    async def mount(self, ctx: Context, resolved: ResolvedConfig) -> dict[str, ForkScope]:
        """Validate all entries strictly, then mount them onto ``ctx`` atomically."""
        validated = self.validate_resolved(resolved)
        mounted: dict[str, ForkScope] = {}
        try:
            for entry, plugin, parsed_config in validated:
                fork_scope = await ctx.plugin(plugin, parsed_config, entry_id=entry.entry_id)
                mounted[entry.entry_id] = fork_scope
        except Exception:
            for fork_scope in reversed(list(mounted.values())):
                await fork_scope.dispose()
            raise
        return mounted
