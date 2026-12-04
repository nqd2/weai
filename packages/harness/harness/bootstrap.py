"""Harness application bootstrap wiring Wave 1-3 built-in plugins into ConfigRegistry."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict

from harness.config.loader import resolve_4_layers
from harness.config.registry import ConfigRegistry, PluginFactory
from harness.config.schema import PatchLayer, ProfileSpec, ResolvedConfig
from harness.kernel.context import Context
from harness.kernel.scope import ForkScope
from harness.plugins.a2ui.plugin import A2UIToolPlugin
from harness.plugins.agent_loop.plugin import AgentLoopPlugin
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.budget_compaction import BudgetCompactionPlugin
from harness.plugins.core_tools import CoreToolsPlugin
from harness.plugins.creator_mode.plugin import CreatorModePlugin
from harness.plugins.execution import DockerSandboxExecutionPlugin, LocalHostExecutionPlugin
from harness.plugins.hooks import HookProtocolPlugin
from harness.plugins.mcp_bridge import McpBridgePlugin
from harness.plugins.memory import MemoryPlugin
from harness.plugins.models import AnthropicModelPlugin, ModelRetryPlugin, OpenAIModelPlugin
from harness.plugins.plan_mode import PlanModePlugin
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.skills import SkillsPlugin
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.subagents import SubagentsPlugin
from harness.plugins.tool_guard.config import PermissionMode, ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.plugins.tool_guard.policy import GuardedApprovalService
from harness.seams.approval import APPROVAL_SERVICE
from harness.seams.artifacts import ARTIFACT_SERVICE
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE
from harness.seams.tools import TOOL_SERVICE

if TYPE_CHECKING:
    pass


class _ApprovalPluginSchema(BaseModel):
    """Configuration schema for harness.approval_local and harness.approval_fail_closed."""

    model_config = ConfigDict(extra='allow')

    default_policy: Literal['allow', 'ask', 'deny'] = 'ask'
    mode: PermissionMode | None = None
    allow_patterns: tuple[str, ...] = ()
    ask_patterns: tuple[str, ...] = ()
    deny_patterns: tuple[str, ...] = ()


def _policy_to_mode(policy: str, explicit_mode: PermissionMode | None, *, fail_closed: bool) -> PermissionMode:
    if explicit_mode is not None:
        return explicit_mode
    if fail_closed or policy == 'deny':
        return 'plan'
    if policy == 'allow':
        return 'full'
    return 'ask'


class _ApprovalPolicyPlugin:
    """Profile-compatible approval plugin bridging default_policy config to GuardedApprovalService."""

    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = _ApprovalPluginSchema

    def __init__(self, *, fail_closed: bool = False) -> None:
        self.name = 'approval-fail-closed' if fail_closed else 'approval-local'
        self._fail_closed = fail_closed

    async def apply(self, ctx: Context, config: Any = None) -> None:
        cfg_map = config.model_dump() if isinstance(config, BaseModel) else dict(config or {})
        policy = 'deny' if self._fail_closed else str(cfg_map.get('default_policy', 'ask'))
        mode = _policy_to_mode(policy, cfg_map.get('mode'), fail_closed=self._fail_closed)
        handler = None if self._fail_closed else cfg_map.get('approval_handler')
        guard_cfg = ToolGuardConfig(
            mode=mode,
            allow_patterns=tuple(str(p) for p in cfg_map.get('allow_patterns', ())),
            ask_patterns=tuple(str(p) for p in cfg_map.get('ask_patterns', ())),
            deny_patterns=tuple(str(p) for p in cfg_map.get('deny_patterns', ())),
            approval_handler=handler,
            provide_approval_service=True,
        )
        service = GuardedApprovalService(guard_cfg)
        ctx.provide(APPROVAL_SERVICE, service)


class _DefaultToolsBundlePlugin:
    """Profile-compatible tools plugin mounting ToolGuardLedgerPlugin and CoreToolsPlugin."""

    name: str = 'tools-default'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        cfg = dict(config) if isinstance(config, Mapping) else {}
        existing_approval = ctx.try_get(APPROVAL_SERVICE)
        if 'mode' not in cfg and isinstance(existing_approval, GuardedApprovalService):
            cfg['mode'] = existing_approval._config.mode
            if existing_approval._config.allow_patterns and 'allow_patterns' not in cfg:
                cfg['allow_patterns'] = existing_approval._config.allow_patterns
            if existing_approval._config.ask_patterns and 'ask_patterns' not in cfg:
                cfg['ask_patterns'] = existing_approval._config.ask_patterns
            if existing_approval._config.deny_patterns and 'deny_patterns' not in cfg:
                cfg['deny_patterns'] = existing_approval._config.deny_patterns
            if existing_approval._config.approval_handler is not None and 'approval_handler' not in cfg:
                cfg['approval_handler'] = existing_approval._config.approval_handler

        cfg.setdefault('provide_approval_service', existing_approval is None)
        await ctx.plugin(ToolGuardLedgerPlugin(), cfg, entry_id='tools:guard_ledger')

        core_cfg = cfg.get('core_tools')
        ctx.inject(
            [FILESYSTEM_SERVICE, SHELL_SERVICE, ARTIFACT_SERVICE, TOOL_SERVICE],
            lambda inj_ctx: inj_ctx.plugin(CoreToolsPlugin(), core_cfg, entry_id='tools:core'),
        )


def build_default_registry(
    *,
    extra_plugins: Mapping[str, PluginFactory] | None = None,
) -> ConfigRegistry:
    """Construct a ConfigRegistry pre-populated with all Wave 1-3 built-in harness plugins."""
    registry = ConfigRegistry()

    builtins: dict[str, PluginFactory] = {
        # Wave 1: persistence, artifacts, config/execution/models
        'harness.storage_sqlite': lambda: SqliteStoragePlugin(),
        'harness.artifacts_local': lambda: LocalArtifactPlugin(),
        'harness.execution_local': lambda: LocalHostExecutionPlugin(),
        'harness.execution_docker': lambda: DockerSandboxExecutionPlugin(),
        'harness.model_openai': lambda: OpenAIModelPlugin(),
        'harness.model_anthropic': lambda: AnthropicModelPlugin(),
        'harness.model_retry': lambda: ModelRetryPlugin(),
        # Wave 2: approvals, prompt, tools, compaction, concrete loop
        'harness.approval_local': lambda: _ApprovalPolicyPlugin(fail_closed=False),
        'harness.approval_fail_closed': lambda: _ApprovalPolicyPlugin(fail_closed=True),
        'harness.prompt_default': lambda: PromptAssemblerPlugin(),
        'harness.tools_default': lambda: _DefaultToolsBundlePlugin(),
        'harness.tool_guard': lambda: ToolGuardLedgerPlugin(),
        'harness.core_tools': lambda: CoreToolsPlugin(),
        'harness.a2ui': lambda: A2UIToolPlugin(),
        'harness.budget_compaction': lambda: BudgetCompactionPlugin(),
        'harness.agent_loop': lambda: AgentLoopPlugin(),
        # Wave 3: agentic behaviors & extensibility
        'harness.plan_mode': lambda: PlanModePlugin(),
        'harness.subagents': lambda: SubagentsPlugin(),
        'harness.memory': lambda: MemoryPlugin(),
        'harness.hooks': lambda: HookProtocolPlugin(),
        'harness.skills': lambda: SkillsPlugin(),
        'harness.mcp': lambda: McpBridgePlugin(),
        'harness.creator_mode': lambda: CreatorModePlugin(),
    }
    for name, factory in builtins.items():
        registry.register(name, factory)

    if extra_plugins:
        for name, factory in extra_plugins.items():
            registry.register(name, factory)

    return registry


class HarnessApp:
    """High-level application wrapper resolving layered config, mounting plugins, and scoping sessions/runs."""

    def __init__(
        self,
        resolved: ResolvedConfig,
        *,
        registry: ConfigRegistry | None = None,
        root_ctx: Context | None = None,
    ) -> None:
        self.resolved = resolved
        self.registry = registry if registry is not None else build_default_registry()
        self.ctx = root_ctx if root_ctx is not None else Context.root(f'harness:{resolved.profile_name}')
        self.mounted: dict[str, ForkScope] = {}
        self._started = False

    @classmethod
    def from_layers(
        cls,
        *,
        profile: ProfileSpec | PatchLayer | Path | str | Mapping[str, Any] | None = 'local_coding',
        base_bundle: ProfileSpec | PatchLayer | Path | Mapping[str, Any] | None = None,
        user_patch: PatchLayer | Path | Mapping[str, Any] | None = None,
        runtime_overlay: PatchLayer | Path | Mapping[str, Any] | None = None,
        registry: ConfigRegistry | None = None,
        root_ctx: Context | None = None,
    ) -> HarnessApp:
        """Resolve 4 config layers and construct a HarnessApp ready to start()."""
        resolved = resolve_4_layers(
            base_bundle=base_bundle,
            profile=profile,
            user_patch=user_patch,
            runtime_overlay=runtime_overlay,
        )
        return cls(resolved, registry=registry, root_ctx=root_ctx)

    async def start(self) -> Context:
        """Validate and mount all enabled plugins from ResolvedConfig onto the root Context."""
        if self._started:
            return self.ctx
        self.ctx._harness_resolved = self.resolved  # type: ignore[attr-defined]
        self.ctx._harness_registry = self.registry  # type: ignore[attr-defined]
        self.mounted = await self.registry.mount(self.ctx, self.resolved)
        await self.ctx.settle()
        self._started = True
        return self.ctx

    async def close(self) -> None:
        """Dispose the root Context and all mounted plugin ForkScopes in LIFO order."""
        self._started = False
        self.mounted.clear()
        await self.ctx.dispose()

    async def dispose(self) -> None:
        """Alias for close()."""
        await self.close()

    def fork_user(self, principal: Any) -> Context:
        """Create an isolated User child Context."""
        return self.ctx.fork_user(principal)

    def fork_session(self, session_id: str, workspace: Any = None) -> Context:
        """Create an isolated Session child Context."""
        return self.ctx.fork_session(session_id, workspace=workspace)

    def fork_run(self, run_id: str, binding: Any = None) -> Context:
        """Create an isolated Run child Context."""
        return self.ctx.fork_run(run_id, binding=binding)

    async def __aenter__(self) -> HarnessApp:
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()
