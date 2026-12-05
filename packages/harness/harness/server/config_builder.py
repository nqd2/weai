"""4-layer configuration, workspace, and model bootstrap builder for HarnessApp."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from harness.bootstrap import HarnessApp
from harness.config.loader import resolve_4_layers, resolve_config
from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, PluginEntry, ProfileSpec, ResolvedConfig
from harness.plugins.models import assert_not_ollama
from harness.seams.model import MODEL_SERVICE


def is_model_provider_entry(entry: PluginEntry, registry: ConfigRegistry | None = None) -> bool:
    """Detect whether an enabled PluginEntry provides model/provider capability by role or metadata."""
    if not entry.enabled:
        return False
    if entry.entry_id in ('model', 'provider_gateway'):
        return True
    if entry.plugin.startswith('harness.model_'):
        return True
    if entry.config.get('capability') == 'model' or entry.config.get('role') in ('model', 'provider_gateway'):
        return True
    if registry is not None and registry.has(entry.plugin):
        plugin, _ = registry.instantiate(entry.plugin)
        provides = getattr(plugin, 'provides', ())
        if MODEL_SERVICE in provides:
            return True
    return False


def choose_model_entry(model: str | None) -> PluginEntry:
    """Select default model provider PluginEntry from model prefix and API key env."""
    chosen = model
    anthropic_key = os.environ.get('ANTHROPIC_API_KEY', '')
    openai_key = os.environ.get('OPENAI_API_KEY', '')
    use_anthropic = bool(
        (chosen and chosen.lower().startswith('claude'))
        or (not chosen and anthropic_key and not openai_key)
    )
    if use_anthropic:
        return PluginEntry(
            entry_id='model',
            plugin='harness.model_anthropic',
            enabled=True,
            config={
                'api_key': anthropic_key,
                'default_model': chosen or 'claude-sonnet-4-20250514',
            },
        )
    return PluginEntry(
        entry_id='model',
        plugin='harness.model_openai',
        enabled=True,
        config={
            'api_key': openai_key,
            'base_url': os.environ.get('OPENAI_BASE_URL') or None,
            'default_model': chosen or 'gpt-4o-mini',
        },
    )


def build_workspace_entries(base: ResolvedConfig, workspace: Path) -> list[PluginEntry]:
    """Rebase relative execution, storage, and artifact paths onto workspace."""
    ws_root = workspace.resolve()
    entries: list[PluginEntry] = []
    exec_entry = base.get_entry('execution')
    if exec_entry is not None and exec_entry.enabled:
        cfg = dict(exec_entry.config)
        cfg['root'] = str(ws_root)
        entries.append(PluginEntry(entry_id='execution', plugin=exec_entry.plugin, enabled=True, config=cfg))

    storage_entry = base.get_entry('storage')
    if storage_entry is not None and storage_entry.enabled and storage_entry.plugin == 'harness.storage_sqlite':
        db_raw = str(storage_entry.config.get('db_path', '.harness/state.db'))
        if db_raw != ':memory:' and not Path(db_raw).is_absolute():
            cfg = dict(storage_entry.config)
            cfg['db_path'] = str(ws_root / db_raw)
            entries.append(PluginEntry(entry_id='storage', plugin=storage_entry.plugin, enabled=True, config=cfg))

    art_entry = base.get_entry('artifacts')
    if art_entry is not None and art_entry.enabled and art_entry.plugin == 'harness.artifacts_local':
        art_raw = str(art_entry.config.get('root_dir', '.harness/artifacts'))
        if not Path(art_raw).is_absolute():
            cfg = dict(art_entry.config)
            cfg['root_dir'] = str(ws_root / art_raw)
            entries.append(PluginEntry(entry_id='artifacts', plugin=art_entry.plugin, enabled=True, config=cfg))

    return entries


def build_configured_harness_app(
    *,
    profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = 'local_coding',
    user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
    registry: ConfigRegistry | None = None,
    workspace: str | Path | None = None,
    model: str | None = None,
) -> HarnessApp:
    """Resolve 4 config layers with optional workspace/model overrides and construct HarnessApp."""
    if model:
        assert_not_ollama(model=model)
    base = resolve_4_layers(profile=profile, user_patch=user_patch, runtime_overlay=runtime_overlay)
    overrides: list[PluginEntry] = []
    if workspace is not None:
        overrides.extend(build_workspace_entries(base, Path(workspace)))
    if model:
        loop_entry = base.get_entry('agent_loop')
        if loop_entry is not None and loop_entry.enabled:
            cfg = dict(loop_entry.config)
            cfg['default_model'] = model
            overrides.append(PluginEntry(entry_id='agent_loop', plugin=loop_entry.plugin, enabled=True, config=cfg))

    has_model_plugin = any(is_model_provider_entry(entry, registry) for entry in base.plugins)
    if not has_model_plugin:
        overrides.append(choose_model_entry(model))

    if not overrides:
        return HarnessApp(base, registry=registry)

    base_spec = ProfileSpec(
        name=base.profile_name,
        execution_mode=base.execution_mode,
        allow_code_plugins=base.allow_code_plugins,
        plugins=list(base.plugins),
        settings=dict(base.settings),
    )
    overlay = PatchLayer(layer='runtime_overlay', name='runtime-overrides', plugins=overrides)
    final = resolve_config([base_spec, overlay])
    return HarnessApp(final, registry=registry)
