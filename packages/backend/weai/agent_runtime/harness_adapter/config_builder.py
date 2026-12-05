"""Four-layer weai_enterprise profile resolution and Harness plugin registry assembly."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException
from harness.bootstrap import build_default_registry
from harness.config.loader import resolve_4_layers
from harness.config.registry import ConfigRegistry, ConfigRegistryError
from harness.config.schema import PatchLayer, PluginEntry, ResolvedConfig
from harness.kernel.context import Context

from ..artifacts import AgentArtifactStore
from ..contracts import HARNESS_ENGINE_TYPE, HARNESS_ENGINE_VERSION
from ..repository import AgentRepository
from .plugins.approval_plugin import WeAIApprovalConfig, WeAIApprovalPlugin
from .plugins.document_plugin import WeAIDocumentPlugin
from .plugins.google_workspace_plugin import WeAIGoogleWorkspacePlugin
from .plugins.guard_and_ui_plugins import WeAIA2UIPlugin, WeAIToolGuardPlugin
from .plugins.sandbox_plugin import WeAISandboxPlugin
from .provider_plugin import ProviderGatewayConfig, WeAIProviderGatewayPlugin
from .storage.plugin import WeAIPostgresStoragePlugin
from .transport_plugin import TransportConfig, WeAISocketIOTransportPlugin


class WeAIRuntimeAdapterPlugin:
    """Profile plugin for ``weai.runtime_adapter`` providing PostgreSQL storage and binding checks."""

    name: str = 'weai-runtime-adapter'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(
        self,
        repository: AgentRepository | None = None,
        *,
        artifact_store: AgentArtifactStore | None = None,
    ) -> None:
        self._repository = repository
        self._artifact_store = artifact_store

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAIPostgresStoragePlugin and enforce ConversationEngineBinding on turns."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        expected_type = str(cfg.get('engine_type', HARNESS_ENGINE_TYPE))
        expected_version = str(cfg.get('engine_version', HARNESS_ENGINE_VERSION))
        repo = cfg.get('repository') or self._repository
        art_store = cfg.get('artifact_store') or self._artifact_store

        await ctx.plugin(
            WeAIPostgresStoragePlugin(repo, artifact_store=art_store),
            {'repository': repo, 'artifact_store': art_store},
            entry_id='weai:postgres_storage',
        )

        async def _enforce_binding(payload: Mapping[str, Any]) -> None:
            binding = payload.get('binding')
            if binding is not None and (
                getattr(binding, 'engine_type', None) != expected_type
                or getattr(binding, 'engine_version', None) != expected_version
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        'code': 'runtime_binding_mismatch',
                        'message': (
                            f'Run binding {binding.engine_type}:{binding.engine_version} '
                            f'mismatches {expected_type}:{expected_version}'
                        ),
                    },
                )

        ctx.events.on('agent/turn-starting', _enforce_binding)


def build_overlay_plugins(
    *,
    engine_type: str,
    engine_version: str,
    max_steps: int,
    tool_guard_config: Mapping[str, Any],
    sandbox_config: Mapping[str, Any],
    google_workspace_config: Mapping[str, Any],
    enable_sandbox: bool,
    enable_google_workspace: bool,
) -> list[PluginEntry]:
    """Build the runtime_overlay plugin entries for the weai_enterprise profile."""
    plugins: list[PluginEntry] = [
        PluginEntry(
            entry_id='runtime_adapter',
            plugin='weai.runtime_adapter',
            enabled=True,
            config={
                'engine_type': engine_type,
                'engine_version': engine_version,
            },
        ),
        PluginEntry(
            entry_id='agent_loop',
            plugin='harness.agent_loop',
            enabled=True,
            config={
                'max_steps': max_steps,
                'engine_type': engine_type,
                'engine_version': engine_version,
            },
        ),
    ]
    if tool_guard_config:
        plugins.append(
            PluginEntry(
                entry_id='tool_guard',
                plugin='weai.tool_guard',
                enabled=True,
                config={'quarantine_unknown_outcomes': True, **tool_guard_config},
            )
        )
    if enable_sandbox:
        plugins.append(
            PluginEntry(
                entry_id='sandbox',
                plugin='weai.sandbox',
                enabled=True,
                config={'mode': sandbox_config.get('mode', 'read-only'), **sandbox_config},
            )
        )
    if enable_google_workspace:
        plugins.append(
            PluginEntry(
                entry_id='google_workspace',
                plugin='weai.google_workspace',
                enabled=True,
                config=dict(google_workspace_config),
            )
        )
    plugins.append(
        PluginEntry(
            entry_id='a2ui',
            plugin='weai.a2ui',
            enabled=True,
            config={},
        )
    )
    return plugins


def build_resolved_config(
    *,
    engine_type: str,
    engine_version: str,
    max_steps: int,
    tool_guard_config: Mapping[str, Any],
    sandbox_config: Mapping[str, Any],
    google_workspace_config: Mapping[str, Any],
    enable_sandbox: bool,
    enable_google_workspace: bool,
    user_patch: PatchLayer | Mapping[str, Any] | None = None,
    runtime_overlay: PatchLayer | Mapping[str, Any] | None = None,
) -> ResolvedConfig:
    """Resolve the 4-layer weai_enterprise configuration while enforcing allow_code_plugins=False."""
    overlay_plugins = build_overlay_plugins(
        engine_type=engine_type,
        engine_version=engine_version,
        max_steps=max_steps,
        tool_guard_config=tool_guard_config,
        sandbox_config=sandbox_config,
        google_workspace_config=google_workspace_config,
        enable_sandbox=enable_sandbox,
        enable_google_workspace=enable_google_workspace,
    )
    if isinstance(runtime_overlay, PatchLayer):
        overlay_plugins.extend(runtime_overlay.plugins)
        if runtime_overlay.allow_code_plugins is True:
            raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
    elif isinstance(runtime_overlay, Mapping):
        if runtime_overlay.get('allow_code_plugins') is True:
            raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
        for item in runtime_overlay.get('plugins', ()):
            overlay_plugins.append(item if isinstance(item, PluginEntry) else PluginEntry.model_validate(item))

    layer = PatchLayer(
        layer='runtime_overlay',
        name='weai-harness-overlay',
        allow_code_plugins=False,
        plugins=overlay_plugins,
    )
    resolved = resolve_4_layers(
        profile='weai_enterprise',
        user_patch=user_patch,
        runtime_overlay=layer,
    )
    if resolved.allow_code_plugins:
        raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
    return resolved


def build_harness_registry(
    *,
    repository: AgentRepository | None,
    artifact_store: AgentArtifactStore | None,
    provider_config: ProviderGatewayConfig | Mapping[str, Any] | None,
    transport_config: TransportConfig | Mapping[str, Any] | None,
    approval_config: WeAIApprovalConfig | Mapping[str, Any] | None,
    document_handlers: Mapping[str, Any],
    extra_plugins: Mapping[str, Any],
) -> ConfigRegistry:
    """Assemble the ConfigRegistry with all WeAI capability seam plugins."""
    provider_cfg = (
        provider_config
        if isinstance(provider_config, ProviderGatewayConfig)
        else ProviderGatewayConfig(**dict(provider_config or {}))
    )
    transport_cfg = (
        transport_config
        if isinstance(transport_config, TransportConfig)
        else TransportConfig(repository=repository, **dict(transport_config or {}))
    )
    approval_cfg = (
        approval_config
        if isinstance(approval_config, WeAIApprovalConfig)
        else WeAIApprovalConfig(repository=repository, **dict(approval_config or {}))
    )
    plugins: dict[str, Any] = {
        'weai.runtime_adapter': lambda: WeAIRuntimeAdapterPlugin(
            repository, artifact_store=artifact_store
        ),
        'weai.storage_postgres': lambda: WeAIPostgresStoragePlugin(
            repository, artifact_store=artifact_store
        ),
        'weai.event_sink': lambda: WeAISocketIOTransportPlugin(transport_cfg),
        'weai.provider_gateway': lambda: WeAIProviderGatewayPlugin(provider_cfg),
        'weai.tool_guard': lambda: WeAIToolGuardPlugin(),
        'weai.document_api': lambda: WeAIDocumentPlugin(handlers=document_handlers),
        'weai.approval_bridge': lambda: WeAIApprovalPlugin(approval_cfg),
        'weai.sandbox': lambda: WeAISandboxPlugin(),
        'weai.google_workspace': lambda: WeAIGoogleWorkspacePlugin(),
        'weai.a2ui': lambda: WeAIA2UIPlugin(),
        **extra_plugins,
    }
    return build_default_registry(extra_plugins=plugins)
