"""CreatorModeService and CREATOR_MODE_SERVICE key coordinating Tier 1 and Tier 2 actions."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.config.registry import ConfigRegistry
from harness.config.schema import ResolvedConfig
from harness.kernel.scope import ForkScope
from harness.kernel.service import ServiceKey
from harness.plugins.creator_mode import code_loader, declarative, introspection
from harness.plugins.creator_mode.schemas import (
    CreatorModeConfig,
    DeclarativeProfilePatchSchema,
    DeclarativeSkillSchema,
    LoadPythonPluginSchema,
    ProposePythonPluginSchema,
    PythonPluginProposal,
)
from harness.plugins.mcp_bridge.config import McpServerConfigSchema
from harness.seams.approval import ApprovalResolution

if TYPE_CHECKING:
    from harness.kernel.context import Context


class CreatorModeService:
    """Two-tier runtime introspection, declarative hot-reload, and gated local Python plugin loader."""

    def __init__(self, *, ctx: Context, config: CreatorModeConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._applied_patches: list[dict[str, Any]] = []
        self._mounted_forks: dict[tuple[int, str], tuple[ForkScope, Any]] = {}
        self._proposals: dict[str, PythonPluginProposal] = {}
        self._guard_approved_calls: set[tuple[str, str]] = set()

    def _mark_guard_approved(self, run_id: str, call_id: str) -> None:
        self._guard_approved_calls.add((run_id, call_id))

    def _consume_guard_approved(self, run_id: str, call_id: str) -> bool:
        key = (run_id, call_id)
        if key in self._guard_approved_calls:
            self._guard_approved_calls.discard(key)
            return True
        return False

    def _resolved_config(self) -> ResolvedConfig | None:
        if self._config.resolved_config is not None:
            return self._config.resolved_config
        return getattr(self._ctx._root_context(), '_harness_resolved', None)

    def _config_registry(self) -> ConfigRegistry | None:
        if self._config.config_registry is not None:
            return self._config.config_registry
        return getattr(self._ctx._root_context(), '_harness_registry', None)

    def allow_code_plugins(self) -> bool:
        """Return effective Tier 2 permission (fail-closed if either plugin or profile forbids it)."""
        resolved = self._resolved_config()
        if resolved is not None and not resolved.allow_code_plugins:
            return False
        return bool(self._config.allow_code_plugins)

    def _workspace_path(self) -> Path:
        return Path(self._config.workspace_root).resolve()

    def _plugins_root(self) -> Path:
        raw = Path(self._config.plugins_dir)
        return raw if raw.is_absolute() else (self._workspace_path() / raw)

    def _skills_root(self) -> Path:
        raw = Path(self._config.skills_dir)
        return raw if raw.is_absolute() else (self._workspace_path() / raw)

    def _resolve_target_context(self, target_scope: str, override_ctx: Context | None = None) -> Context:
        if override_ctx is not None:
            return override_ctx
        if target_scope == 'current':
            return self._ctx
        cur: Context | None = self._ctx._service_host
        while cur is not None:
            if cur.scope_level == target_scope:
                return cur
            cur = cur.parent
        return self._ctx

    def list_active_plugins(self, *, owner_id: str | None = None) -> list[dict[str, Any]]:
        """Tier 1: list active ForkScope plugins visible to ``owner_id``."""
        return introspection.list_active_plugins(self._ctx, owner_id=owner_id)

    def inspect_services(self, *, target_ctx: Context | None = None) -> list[dict[str, Any]]:
        """Tier 1: inspect registered services visible from ``target_ctx``."""
        return introspection.inspect_services(self._ctx, target_ctx=target_ctx)

    def list_config_layers(self) -> dict[str, Any]:
        """Tier 1: return resolved config layers, effective policy flags, and runtime patches."""
        return introspection.list_config_layers(
            self._resolved_config(),
            allow_code_plugins=self.allow_code_plugins(),
            applied_patches=self._applied_patches,
        )

    async def apply_profile_patch(
        self,
        raw_patch: Mapping[str, Any] | DeclarativeProfilePatchSchema,
        *,
        target_ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Tier 1: validate a declarative profile patch and hot-apply/reload onto target Context."""
        schema = (
            raw_patch
            if isinstance(raw_patch, DeclarativeProfilePatchSchema)
            else DeclarativeProfilePatchSchema.model_validate(dict(raw_patch))
        )
        dest = self._resolve_target_context(schema.target_scope, target_ctx)
        return await declarative.apply_profile_patch(
            ctx=self._ctx,
            dest=dest,
            registry=self._config_registry(),
            resolved_cfg=self._resolved_config(),
            allow_code_plugins=self.allow_code_plugins(),
            mounted_forks=self._mounted_forks,
            applied_patches=self._applied_patches,
            raw_patch=schema,
        )

    async def register_declarative_skill(
        self,
        raw_skill: Mapping[str, Any] | DeclarativeSkillSchema,
    ) -> dict[str, Any]:
        """Tier 1: validate a declarative SKILL.md bundle, persist or register, and hot-reload SKILL_SERVICE."""
        return await declarative.register_declarative_skill(
            ctx=self._ctx,
            skills_root=self._skills_root(),
            raw_skill=raw_skill,
        )

    async def register_declarative_mcp_server(
        self,
        raw_server: Mapping[str, Any] | McpServerConfigSchema,
    ) -> dict[str, Any]:
        """Tier 1: validate MCP server config via Pydantic and mount/reload its ForkScope."""
        return await declarative.register_declarative_mcp_server(
            ctx=self._ctx,
            raw_server=raw_server,
        )

    async def propose_python_plugin(
        self,
        raw_proposal: Mapping[str, Any] | ProposePythonPluginSchema,
    ) -> PythonPluginProposal:
        """Tier 2 (local only): run AST/import safety check, write candidate, and return unified diff."""
        return await code_loader.propose_python_plugin(
            allow_code_plugins=self.allow_code_plugins(),
            plugins_root=self._plugins_root(),
            proposals=self._proposals,
            raw_proposal=raw_proposal,
        )

    async def load_python_plugin(
        self,
        raw_load: Mapping[str, Any] | LoadPythonPluginSchema,
        *,
        owner_id: str = 'local-user',
        run_id: str = 'creator-run',
        session_id: str = 'creator-session',
        target_ctx: Context | None = None,
        approval_resolution: ApprovalResolution | None = None,
    ) -> dict[str, Any]:
        """Tier 2 (local only): verify safety + approval, import, and mount in isolated ForkScope with rollback."""
        schema = (
            raw_load
            if isinstance(raw_load, LoadPythonPluginSchema)
            else LoadPythonPluginSchema.model_validate(dict(raw_load))
        )
        dest = self._resolve_target_context(schema.target_scope, target_ctx)
        return await code_loader.load_python_plugin(
            ctx=self._ctx,
            dest=dest,
            allow_code_plugins=self.allow_code_plugins(),
            plugins_root=self._plugins_root(),
            mounted_forks=self._mounted_forks,
            raw_load=schema,
            owner_id=owner_id,
            run_id=run_id,
            session_id=session_id,
            approval_resolution=approval_resolution,
        )


CREATOR_MODE_SERVICE: ServiceKey[CreatorModeService] = ServiceKey('creator_mode')
