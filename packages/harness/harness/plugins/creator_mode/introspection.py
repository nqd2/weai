"""Tier 1 runtime introspection and secret redaction helpers for Creator Mode."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from harness.config.schema import ResolvedConfig
from harness.kernel.scope import EffectScope, ForkScope

if TYPE_CHECKING:
    from harness.kernel.context import Context

_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'api_key', 'credential', 'authorization')


def redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of a mapping with secret-looking keys redacted."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        lowered = str(key).lower()
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            out[str(key)] = '***REDACTED***'
        elif isinstance(value, Mapping):
            out[str(key)] = redact_mapping(value)
        else:
            out[str(key)] = value
    return out


def redact_config_value(value: Any) -> Any:
    """Redact secret-looking keys from mappings or Pydantic models."""
    if isinstance(value, Mapping):
        return redact_mapping(value)
    if isinstance(value, BaseModel):
        return redact_mapping(value.model_dump())
    return value


def collect_fork_scopes(root_scope: EffectScope, *, owner_id: str | None) -> list[dict[str, Any]]:
    """Collect active ForkScope plugin records visible to owner_id."""
    records: list[dict[str, Any]] = []

    def _walk(scope: EffectScope) -> None:
        for child in list(scope._children):
            if owner_id and child.name.startswith('user:') and child.name != f'user:{owner_id}':
                continue
            if isinstance(child, ForkScope):
                plugin_obj = child.plugin
                records.append(
                    {
                        'entry_id': child.entry_id or child.name,
                        'name': child.name,
                        'plugin_name': getattr(plugin_obj, 'name', type(plugin_obj).__name__),
                        'plugin_class': type(plugin_obj).__name__,
                        'active': child.active,
                        'disposed': child.disposed,
                        'config': redact_config_value(child.config),
                    }
                )
            _walk(child)

    _walk(root_scope)
    return records


def list_active_plugins(ctx: Context, *, owner_id: str | None = None) -> list[dict[str, Any]]:
    """Tier 1: list active ForkScope plugins visible to ``owner_id``."""
    root = ctx._root_context()
    return collect_fork_scopes(root.scope, owner_id=owner_id)


def inspect_services(ctx: Context, *, target_ctx: Context | None = None) -> list[dict[str, Any]]:
    """Tier 1: inspect registered services visible from ``target_ctx``."""
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    cur: Context | None = (target_ctx or ctx)._service_host
    while cur is not None:
        for key, (impl, _) in cur._services.items():
            if key.name in seen:
                continue
            seen.add(key.name)
            items.append(
                {
                    'service': key.name,
                    'impl_type': type(impl).__name__,
                    'scope_level': cur.scope_level,
                    'scope_name': cur.name,
                }
            )
        cur = cur.parent
    items.sort(key=lambda item: item['service'])
    return items


def list_config_layers(
    resolved: ResolvedConfig | None,
    *,
    allow_code_plugins: bool,
    applied_patches: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Tier 1: return resolved config layers, effective policy flags, and runtime patches."""
    if resolved is None:
        return {
            'profile_name': 'dynamic',
            'execution_mode': 'read-only',
            'allow_code_plugins': allow_code_plugins,
            'layers_applied': [],
            'plugins': [],
            'settings': {},
            'runtime_patches': list(applied_patches),
        }
    return {
        'profile_name': resolved.profile_name,
        'execution_mode': resolved.execution_mode,
        'allow_code_plugins': allow_code_plugins,
        'layers_applied': list(resolved.layers_applied),
        'plugins': [
            {
                'entry_id': entry.entry_id,
                'plugin': entry.plugin,
                'enabled': entry.enabled,
                'config': redact_mapping(entry.config),
            }
            for entry in resolved.plugins
        ],
        'settings': redact_mapping(resolved.settings),
        'runtime_patches': list(applied_patches),
    }
