"""Two-tier Creator Mode plugin: safe declarative extensions (Tier 1) and gated Python plugins (Tier 2)."""

from __future__ import annotations

import ast as py_ast
import difflib
import hashlib
import importlib.util
import re
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, PluginEntry, ResolvedConfig
from harness.kernel.scope import EffectScope, ForkScope
from harness.kernel.service import ServiceKey
from harness.plugins.mcp_bridge import McpServerConfigSchema
from harness.plugins.skills import LocalSkillService, build_in_memory_bundle
from harness.seams.approval import APPROVAL_SERVICE, ApprovalDecision, ApprovalRequest, ApprovalResolution
from harness.seams.mcp import MCP_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context

_NAME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
_SKILL_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')
_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'api_key', 'credential', 'authorization')

_FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        'builtins',
        'ctypes',
        'fcntl',
        'http',
        'httpx',
        'importlib',
        'marshal',
        'multiprocessing',
        'os',
        'pickle',
        'pty',
        'requests',
        'shutil',
        'socket',
        'subprocess',
        'sys',
        'urllib',
        'weai',
        'winreg',
    }
)
_FORBIDDEN_CALL_NAMES = frozenset({'__import__', 'breakpoint', 'compile', 'eval', 'exec', 'open'})
_FORBIDDEN_ATTRS = frozenset(
    {'__bases__', '__builtins__', '__code__', '__dict__', '__globals__', '__import__', '__mro__', '__subclasses__'}
)


class CreatorModeError(RuntimeError):
    """Base error raised by CreatorModePlugin."""


class UnsafePluginError(CreatorModeError, PermissionError):
    """Raised when a Tier 2 candidate Python plugin fails static AST/import safety checks."""


class DeclarativeProfilePatchSchema(BaseModel):
    """Strict schema for Tier 1 hot-reloadable profile patches."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(default='creator-patch', min_length=1)
    layer: Literal['user_patch', 'runtime_overlay'] = 'user_patch'
    plugins: list[PluginEntry] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    allow_code_plugins: bool | None = None
    target_scope: Literal['user', 'session', 'current'] = 'session'


class DeclarativeSkillSchema(BaseModel):
    """Strict schema for Tier 1 hot-reloadable SKILL.md skill creation."""

    model_config = ConfigDict(extra='forbid')

    skill_id: str = Field(min_length=1, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    version: str | None = None
    permissions: list[str] = Field(default_factory=list)
    resources: dict[str, str] = Field(default_factory=dict)
    write_to_disk: bool = True


class ProposePythonPluginSchema(BaseModel):
    """Strict schema for Tier 2 candidate Python plugin proposal."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
    code: str = Field(min_length=1)


class LoadPythonPluginSchema(BaseModel):
    """Strict schema for Tier 2 Python plugin loading."""

    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
    entry_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    target_scope: Literal['user', 'session', 'current'] = 'session'


@dataclass(frozen=True, slots=True)
class StaticSafetyReport:
    """Result of static AST and import safety analysis on a candidate Python plugin."""

    safe: bool
    violations: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PythonPluginProposal:
    """Result of proposing a Tier 2 candidate Python plugin."""

    proposal_id: str
    name: str
    path: Path
    sha256: str
    diff: str
    safety: StaticSafetyReport
    mutates: bool = True
    requires_approval: bool = True


@dataclass(frozen=True, slots=True)
class CreatorModeConfig:
    """Configuration for CreatorModePlugin."""

    allow_code_plugins: bool = False
    workspace_root: str | Path = '.'
    plugins_dir: str = '.harness/plugins'
    skills_dir: str = '.harness/skills'
    resolved_config: ResolvedConfig | None = None
    config_registry: ConfigRegistry | None = None


def _resolve_config(config: Any) -> CreatorModeConfig:
    if config is None:
        return CreatorModeConfig()
    if isinstance(config, CreatorModeConfig):
        return config
    if isinstance(config, Mapping):
        return CreatorModeConfig(
            allow_code_plugins=bool(config.get('allow_code_plugins', False)),
            workspace_root=config.get('workspace_root', '.'),
            plugins_dir=str(config.get('plugins_dir', '.harness/plugins')),
            skills_dir=str(config.get('skills_dir', '.harness/skills')),
            resolved_config=config.get('resolved_config'),
            config_registry=config.get('config_registry'),
        )
    raise TypeError(f'Unsupported CreatorModePlugin config: {type(config).__name__}')


def _redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        lowered = str(key).lower()
        if any(part in lowered for part in _SECRET_KEY_PARTS):
            out[str(key)] = '***REDACTED***'
        elif isinstance(value, Mapping):
            out[str(key)] = _redact_mapping(value)
        else:
            out[str(key)] = value
    return out


def _redact_config_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _redact_mapping(value)
    if isinstance(value, BaseModel):
        return _redact_mapping(value.model_dump())
    return value


def _check_import_node(node: py_ast.Import | py_ast.ImportFrom, imports: list[str], violations: list[str]) -> None:
    if isinstance(node, py_ast.Import):
        for alias in node.names:
            root = alias.name.split('.', 1)[0]
            imports.append(alias.name)
            if root in _FORBIDDEN_IMPORT_ROOTS:
                violations.append(f'Forbidden import {alias.name!r} at line {node.lineno}')
        return
    if node.module:
        root = node.module.split('.', 1)[0]
        imports.append(node.module)
        if root in _FORBIDDEN_IMPORT_ROOTS:
            violations.append(f'Forbidden import from {node.module!r} at line {node.lineno}')


def _check_expr_node(node: py_ast.AST, violations: list[str]) -> None:
    if isinstance(node, py_ast.Call) and isinstance(node.func, py_ast.Name):
        if node.func.id in _FORBIDDEN_CALL_NAMES:
            violations.append(f'Forbidden builtin call {node.func.id}() at line {node.lineno}')
    elif isinstance(node, py_ast.Attribute) and node.attr in _FORBIDDEN_ATTRS:
        violations.append(f'Forbidden dunder attribute {node.attr!r} at line {node.lineno}')


def analyze_python_plugin_source(source: str) -> StaticSafetyReport:
    """Inspect Python plugin source with AST for dangerous imports, calls, and dunder escapes."""
    try:
        tree = py_ast.parse(source)
    except SyntaxError as exc:
        return StaticSafetyReport(safe=False, violations=(f'SyntaxError at line {exc.lineno}: {exc.msg}',))

    imports: list[str] = []
    violations: list[str] = []
    for node in py_ast.walk(tree):
        if isinstance(node, (py_ast.Import, py_ast.ImportFrom)):
            _check_import_node(node, imports, violations)
        else:
            _check_expr_node(node, violations)

    return StaticSafetyReport(
        safe=len(violations) == 0,
        violations=tuple(violations),
        imports=tuple(dict.fromkeys(imports)),
    )


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.tmp-', dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with open(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _resolve_confined_subdir(base_dir: Path, name: str, *, pattern: re.Pattern[str]) -> Path:
    if not pattern.match(name):
        raise ValueError(f'Invalid plugin/skill identifier {name!r}')
    resolved_base = base_dir.resolve()
    target = (resolved_base / name).resolve()
    try:
        target.relative_to(resolved_base)
    except ValueError as exc:
        raise PermissionError(f'Path escapes directory {resolved_base}: {name!r}') from exc
    return target


def _resolve_confined_file(bundle_dir: Path, rel_path: str) -> Path:
    clean = rel_path.strip().replace('\\', '/')
    if not clean or clean.startswith('/') or '..' in Path(clean).parts:
        raise PermissionError(f'Invalid relative resource path {rel_path!r}')
    resolved_base = bundle_dir.resolve()
    target = (resolved_base / clean).resolve()
    try:
        target.relative_to(resolved_base)
    except ValueError as exc:
        raise PermissionError(f'Resource path {rel_path!r} escapes {resolved_base}') from exc
    return target


def _format_skill_markdown(spec: DeclarativeSkillSchema) -> str:
    perms = ', '.join(spec.permissions)
    lines = [
        '---',
        f'skill_id: {spec.skill_id}',
        f'name: {spec.name}',
        f'description: {spec.description}',
    ]
    if spec.version:
        lines.append(f'version: {spec.version}')
    if perms:
        lines.append(f'permissions: [{perms}]')
    lines.extend(['---', '', spec.instructions.strip(), ''])
    return '\n'.join(lines)


def _collect_fork_scopes(root_scope: EffectScope, *, owner_id: str | None) -> list[dict[str, Any]]:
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
                        'config': _redact_config_value(child.config),
                    }
                )
            _walk(child)

    _walk(root_scope)
    return records


def _extract_plugin_object(module: Any) -> Any:
    if hasattr(module, 'create_plugin') and callable(module.create_plugin):
        return module.create_plugin()
    if hasattr(module, 'plugin'):
        return module.plugin
    if hasattr(module, 'Plugin') and isinstance(module.Plugin, type):
        return module.Plugin()
    for attr_name in dir(module):
        if attr_name.startswith('_'):
            continue
        candidate = getattr(module, attr_name)
        if isinstance(candidate, type) and hasattr(candidate, 'apply') and candidate.__module__ == module.__name__:
            return candidate()
    raise CreatorModeError(f'Module {module.__name__!r} does not define a Plugin class, plugin, or create_plugin()')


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
        root = self._ctx._root_context()
        return _collect_fork_scopes(root.scope, owner_id=owner_id)

    def inspect_services(self, *, target_ctx: Context | None = None) -> list[dict[str, Any]]:
        """Tier 1: inspect registered services visible from ``target_ctx``."""
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        cur: Context | None = (target_ctx or self._ctx)._service_host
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

    def list_config_layers(self) -> dict[str, Any]:
        """Tier 1: return resolved config layers, effective policy flags, and runtime patches."""
        resolved = self._resolved_config()
        if resolved is None:
            return {
                'profile_name': 'dynamic',
                'execution_mode': 'read-only',
                'allow_code_plugins': self.allow_code_plugins(),
                'layers_applied': [],
                'plugins': [],
                'settings': {},
                'runtime_patches': list(self._applied_patches),
            }
        return {
            'profile_name': resolved.profile_name,
            'execution_mode': resolved.execution_mode,
            'allow_code_plugins': self.allow_code_plugins(),
            'layers_applied': list(resolved.layers_applied),
            'plugins': [
                {
                    'entry_id': entry.entry_id,
                    'plugin': entry.plugin,
                    'enabled': entry.enabled,
                    'config': _redact_mapping(entry.config),
                }
                for entry in resolved.plugins
            ],
            'settings': _redact_mapping(resolved.settings),
            'runtime_patches': list(self._applied_patches),
        }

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
        if schema.allow_code_plugins is True and not self.allow_code_plugins():
            raise PermissionError('Cannot enable allow_code_plugins via declarative profile patch')

        dest = self._resolve_target_context(schema.target_scope, target_ctx)
        registry = self._config_registry()
        mounted_entries: list[str] = []

        if schema.plugins:
            if registry is None:
                raise CreatorModeError('Cannot mount declarative plugin entries without a ConfigRegistry')
            validated_entries = self._validate_patch_entries(registry, schema.plugins)
            for entry, plugin_obj, parsed_cfg in validated_entries:
                key = (id(dest), entry.entry_id)
                existing = self._mounted_forks.get(key)
                if existing is not None and not existing[0].disposed:
                    await existing[0].update(parsed_cfg)
                    self._mounted_forks[key] = (existing[0], parsed_cfg)
                elif entry.enabled:
                    fork = await dest.plugin(plugin_obj, parsed_cfg, entry_id=entry.entry_id)
                    self._mounted_forks[key] = (fork, parsed_cfg)
                mounted_entries.append(entry.entry_id)

        patch_record = {
            'name': schema.name,
            'layer': schema.layer,
            'target_scope': dest.scope_level,
            'entries': mounted_entries,
            'settings': _redact_mapping(schema.settings),
        }
        self._applied_patches.append(patch_record)
        await self._ctx.events.serial('creator/profile_patch_applied', patch_record)
        return patch_record

    def _validate_patch_entries(
        self,
        registry: ConfigRegistry,
        entries: Sequence[PluginEntry],
    ) -> list[tuple[PluginEntry, Any, Any]]:
        resolved_cfg = self._resolved_config()
        layer = PatchLayer(layer='runtime_overlay', name='creator-patch', plugins=list(entries))
        resolved = ResolvedConfig(
            profile_name=resolved_cfg.profile_name if resolved_cfg else 'dynamic',
            execution_mode=resolved_cfg.execution_mode if resolved_cfg else 'read-only',
            allow_code_plugins=self.allow_code_plugins(),
            plugins=tuple(layer.plugins),
        )
        return registry.validate_resolved(resolved)

    async def register_declarative_skill(
        self,
        raw_skill: Mapping[str, Any] | DeclarativeSkillSchema,
    ) -> dict[str, Any]:
        """Tier 1: validate a declarative SKILL.md bundle, persist or register, and hot-reload SKILL_SERVICE."""
        schema = (
            raw_skill
            if isinstance(raw_skill, DeclarativeSkillSchema)
            else DeclarativeSkillSchema.model_validate(dict(raw_skill))
        )
        skill_service = self._ctx.try_get(SKILL_SERVICE)
        if skill_service is None:
            raise CreatorModeError('SKILL_SERVICE is not mounted')

        skill_md = _format_skill_markdown(schema)
        bundle_dir: Path | None = None
        if schema.write_to_disk:
            bundle_dir = _resolve_confined_subdir(self._skills_root(), schema.skill_id, pattern=_SKILL_ID_RE)
            _atomic_write_text(bundle_dir / 'SKILL.md', skill_md)
            for rel_path, content in schema.resources.items():
                res_file = _resolve_confined_file(bundle_dir, rel_path)
                _atomic_write_text(res_file, content)

        if isinstance(skill_service, LocalSkillService):
            roots = skill_service._resolved_roots()
            in_roots = bundle_dir is not None and any(
                bundle_dir == r.resolve() or r.resolve() in bundle_dir.parents for r in roots
            )
            if in_roots:
                await skill_service.reload()
                spec = await skill_service.get_skill(schema.skill_id)
            else:
                bundle = build_in_memory_bundle(
                    skill_id=schema.skill_id,
                    name=schema.name,
                    description=schema.description,
                    instructions=schema.instructions,
                    version=schema.version,
                    permissions=schema.permissions,
                    resources=schema.resources,
                )
                spec = await skill_service.register_in_memory(bundle)
        else:
            raise CreatorModeError('Active SKILL_SERVICE does not support declarative hot-reload')

        return {
            'skill_id': spec.skill_id if spec else schema.skill_id,
            'version': spec.version if spec else '',
            'bundle_dir': str(bundle_dir) if bundle_dir else None,
        }

    async def register_declarative_mcp_server(
        self,
        raw_server: Mapping[str, Any] | McpServerConfigSchema,
    ) -> dict[str, Any]:
        """Tier 1: validate MCP server config via Pydantic and mount/reload its ForkScope."""
        schema = (
            raw_server
            if isinstance(raw_server, McpServerConfigSchema)
            else McpServerConfigSchema.model_validate(dict(raw_server))
        )
        mcp_service = self._ctx.try_get(MCP_SERVICE)
        if mcp_service is None or not hasattr(mcp_service, 'reload_server'):
            raise CreatorModeError('MCP_SERVICE with dynamic ForkScope lifecycle is not mounted')
        server_cfg = schema.to_dataclass()
        fork = await mcp_service.reload_server(server_cfg.server_id, server_cfg)
        return {
            'server_id': server_cfg.server_id,
            'fork_name': fork.name,
            'active': fork.active,
        }

    async def propose_python_plugin(
        self,
        raw_proposal: Mapping[str, Any] | ProposePythonPluginSchema,
    ) -> PythonPluginProposal:
        """Tier 2 (local only): run AST/import safety check, write candidate, and return unified diff."""
        if not self.allow_code_plugins():
            raise PermissionError('Tier 2 Python code plugins are hard-blocked (allow_code_plugins=False)')

        schema = (
            raw_proposal
            if isinstance(raw_proposal, ProposePythonPluginSchema)
            else ProposePythonPluginSchema.model_validate(dict(raw_proposal))
        )
        safety = analyze_python_plugin_source(schema.code)
        if not safety.safe:
            raise UnsafePluginError('; '.join(safety.violations))

        plugin_dir = _resolve_confined_subdir(self._plugins_root(), schema.name, pattern=_NAME_RE)
        plugin_file = plugin_dir / 'plugin.py'
        old_lines = plugin_file.read_text(encoding='utf-8').splitlines(keepends=True) if plugin_file.exists() else []
        new_lines = schema.code.splitlines(keepends=True)
        diff = ''.join(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f'a/{schema.name}/plugin.py',
                tofile=f'b/{schema.name}/plugin.py',
            )
        )

        _atomic_write_text(plugin_file, schema.code)
        init_file = plugin_dir / '__init__.py'
        if not init_file.exists():
            _atomic_write_text(init_file, 'from .plugin import *\n')

        digest = hashlib.sha256(schema.code.encode('utf-8')).hexdigest()
        proposal = PythonPluginProposal(
            proposal_id=f'prop-{uuid.uuid4().hex[:12]}',
            name=schema.name,
            path=plugin_file,
            sha256=f'sha256:{digest}',
            diff=diff,
            safety=safety,
        )
        self._proposals[schema.name] = proposal
        return proposal

    async def _require_code_plugin_approval(
        self,
        *,
        name: str,
        plugin_file: Path,
        sha256: str,
        owner_id: str,
        run_id: str,
        session_id: str,
        approval_resolution: ApprovalResolution | None,
    ) -> None:
        if approval_resolution is not None:
            if approval_resolution.approved and approval_resolution.approver_id:
                return
            raise PermissionError(f'Code plugin {name!r} rejected: {approval_resolution.reason}')

        approval_service = self._ctx.try_get(APPROVAL_SERVICE)
        if approval_service is None:
            raise PermissionError('Tier 2 load_python_plugin requires APPROVAL_SERVICE confirmation (fail-closed)')

        req = ApprovalRequest(
            request_id=f'code-plugin:{name}:{sha256[:19]}',
            run_id=run_id,
            session_id=session_id,
            owner_id=owner_id,
            action='load_python_plugin',
            resource_id=str(plugin_file),
            tool_name='load_python_plugin',
            arguments={'name': name, 'path': str(plugin_file), 'sha256': sha256},
            reason=f'Load Tier 2 Python plugin {name!r} ({sha256[:19]})',
        )
        res = await approval_service.request_approval(req)
        if not res.approved or not res.approver_id:
            raise PermissionError(f'Approval denied for Python plugin {name!r}: {res.reason}')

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
        if not self.allow_code_plugins():
            raise PermissionError('Tier 2 Python code plugins are hard-blocked (allow_code_plugins=False)')

        schema = (
            raw_load
            if isinstance(raw_load, LoadPythonPluginSchema)
            else LoadPythonPluginSchema.model_validate(dict(raw_load))
        )
        plugin_dir = _resolve_confined_subdir(self._plugins_root(), schema.name, pattern=_NAME_RE)
        plugin_file = plugin_dir / 'plugin.py'
        if not plugin_file.is_file():
            raise FileNotFoundError(f'Candidate plugin file not found: {plugin_file}')

        source = plugin_file.read_text(encoding='utf-8')
        safety = analyze_python_plugin_source(source)
        if not safety.safe:
            raise UnsafePluginError('; '.join(safety.violations))

        sha256 = f'sha256:{hashlib.sha256(source.encode("utf-8")).hexdigest()}'
        await self._require_code_plugin_approval(
            name=schema.name,
            plugin_file=plugin_file,
            sha256=sha256,
            owner_id=owner_id,
            run_id=run_id,
            session_id=session_id,
            approval_resolution=approval_resolution,
        )

        dest = self._resolve_target_context(schema.target_scope, target_ctx)
        entry_id = schema.entry_id or f'code:{schema.name}'
        key = (id(dest), entry_id)
        previous = self._mounted_forks.get(key)

        module_name = f'_harness_creator_plugin_{schema.name.replace("-", "_")}_{sha256[7:15]}'
        spec = importlib.util.spec_from_file_location(module_name, plugin_file)
        if spec is None or spec.loader is None:
            raise CreatorModeError(f'Could not create import spec for {plugin_file}')

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            plugin_obj = _extract_plugin_object(module)
            if previous is not None and not previous[0].disposed:
                await previous[0].dispose()
            fork = await dest.plugin(plugin_obj, dict(schema.config), entry_id=entry_id)
            self._mounted_forks[key] = (fork, dict(schema.config))
        except Exception:
            sys.modules.pop(module_name, None)
            if previous is not None and previous[0].disposed:
                # Roll back to previous plugin mount if reload failed mid-flight.
                restored = await dest.plugin(previous[0].plugin, previous[1], entry_id=entry_id)
                self._mounted_forks[key] = (restored, previous[1])
            raise

        return {
            'entry_id': entry_id,
            'name': schema.name,
            'sha256': sha256,
            'fork_name': fork.name,
            'active': fork.active,
        }


CREATOR_MODE_SERVICE: ServiceKey[CreatorModeService] = ServiceKey('creator_mode')


def _resolve_tool_approval(service: CreatorModeService, tool_ctx: ToolExecutionContext) -> ApprovalResolution | None:
    raw_res = tool_ctx.metadata.get('approval_resolution')
    if isinstance(raw_res, ApprovalResolution):
        return raw_res
    resolutions = tool_ctx.metadata.get('approval_resolutions')
    if isinstance(resolutions, Mapping):
        maybe = resolutions.get(tool_ctx.call_id)
        if isinstance(maybe, ApprovalResolution):
            return maybe
        if maybe is True:
            return ApprovalResolution(
                request_id=tool_ctx.call_id,
                approved=True,
                approver_id=tool_ctx.principal.user_id,
                reason='Pre-approved by tool guard',
            )
    if service._consume_guard_approved(tool_ctx.run_id, tool_ctx.call_id):
        return ApprovalResolution(
            request_id=tool_ctx.call_id,
            approved=True,
            approver_id=tool_ctx.principal.user_id,
            reason='Approved via ToolService guard',
        )
    return None


async def _dispatch_declarative(service: CreatorModeService, args: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(args.get('kind', '')).strip()
    spec = args.get('spec')
    if not isinstance(spec, Mapping):
        raise ValueError('spec mapping is required')
    if kind == 'profile_patch':
        return await service.apply_profile_patch(spec)
    if kind == 'skill':
        return await service.register_declarative_skill(spec)
    if kind == 'mcp_server':
        return await service.register_declarative_mcp_server(spec)
    raise ValueError(f'Unsupported declarative plugin kind: {kind!r}')


def _build_creator_tool_specs(
    service: CreatorModeService,
) -> tuple[tuple[ToolDefinition, Any], ...]:
    async def _list_plugins(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> list[dict[str, Any]]:
        return service.list_active_plugins(owner_id=tool_ctx.principal.user_id)

    async def _inspect_services(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> list[dict[str, Any]]:
        return service.inspect_services()

    async def _list_layers(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return service.list_config_layers()

    async def _apply_declarative(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return await _dispatch_declarative(service, args)

    async def _propose_code(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        proposal = await service.propose_python_plugin(args)
        return {
            'proposal_id': proposal.proposal_id,
            'name': proposal.name,
            'path': str(proposal.path),
            'sha256': proposal.sha256,
            'diff': proposal.diff,
            'mutates': proposal.mutates,
            'requires_approval': proposal.requires_approval,
        }

    async def _load_code(args: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
        return await service.load_python_plugin(
            args,
            owner_id=tool_ctx.principal.user_id,
            run_id=tool_ctx.run_id,
            session_id=tool_ctx.session_id,
            approval_resolution=_resolve_tool_approval(service, tool_ctx),
        )

    return (
        (
            ToolDefinition(
                name='list_active_plugins',
                description='List active harness plugins and their redacted configurations.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _list_plugins,
        ),
        (
            ToolDefinition(
                name='inspect_services',
                description='Inspect mounted harness capability services visible in the current scope.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _inspect_services,
        ),
        (
            ToolDefinition(
                name='list_config_layers',
                description='List resolved config layers, effective profile, and runtime patches.',
                parameters_schema={'type': 'object', 'properties': {}},
                read_only=True,
                idempotent=True,
            ),
            _list_layers,
        ),
        (
            ToolDefinition(
                name='apply_declarative_plugin',
                description='Validate and hot-apply a Tier 1 declarative profile_patch, skill, or mcp_server.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'kind': {'type': 'string', 'enum': ['profile_patch', 'skill', 'mcp_server']},
                        'spec': {'type': 'object'},
                    },
                    'required': ['kind', 'spec'],
                },
                read_only=False,
                idempotent=False,
            ),
            _apply_declarative,
        ),
        (
            ToolDefinition(
                name='propose_python_plugin',
                description='Tier 2 (local only): AST-check and stage a candidate Python plugin in .harness/plugins.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'name': {'type': 'string'}, 'code': {'type': 'string'}},
                    'required': ['name', 'code'],
                },
                read_only=False,
                idempotent=False,
                requires_approval=True,
            ),
            _propose_code,
        ),
        (
            ToolDefinition(
                name='load_python_plugin',
                description='Tier 2 (local only): approve, import, and mount a staged Python plugin in a ForkScope.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'name': {'type': 'string'},
                        'entry_id': {'type': 'string'},
                        'config': {'type': 'object'},
                        'target_scope': {'type': 'string', 'enum': ['user', 'session', 'current']},
                    },
                    'required': ['name'],
                },
                read_only=False,
                idempotent=False,
                requires_approval=True,
            ),
            _load_code,
        ),
    )


class CreatorModePlugin:
    """Plugin providing Tier 1 safe introspection/declarative hot-reload and Tier 2 gated local code plugins."""

    name: str = 'creator-mode'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount CreatorModeService, register Creator Mode tools, and enforce Tier 2 guard policy."""
        resolved = _resolve_config(config)
        service = CreatorModeService(ctx=ctx, config=resolved)
        ctx.provide(CREATOR_MODE_SERVICE, service)
        ctx.events.on('tool/guard', lambda payload: self._guard_code_plugin_tools(service, payload), priority=-200)
        ctx.events.on(
            'tool/execute',
            lambda payload, nxt: self._record_guard_pass(service, payload, nxt),
            priority=-200,
        )
        ctx.inject([TOOL_SERVICE], lambda inj_ctx: self._register_tools(inj_ctx, service))

    async def _record_guard_pass(
        self,
        service: CreatorModeService,
        payload: Any,
        nxt: Any,
    ) -> Any:
        if isinstance(payload, Mapping) and payload.get('name') == 'load_python_plugin':
            tool_ctx = payload.get('ctx')
            if isinstance(tool_ctx, ToolExecutionContext) and service.allow_code_plugins():
                service._mark_guard_approved(tool_ctx.run_id, tool_ctx.call_id)
        return await nxt(payload)

    def _guard_code_plugin_tools(self, service: CreatorModeService, payload: Any) -> ApprovalDecision | None:
        if not isinstance(payload, Mapping):
            return None
        tool_name = str(payload.get('tool_name', ''))
        if tool_name not in ('propose_python_plugin', 'load_python_plugin'):
            return None
        if not service.allow_code_plugins():
            return ApprovalDecision(
                decision='deny',
                reason=f'Tool {tool_name!r} is hard-blocked because allow_code_plugins=False',
            )
        return ApprovalDecision(
            decision='ask',
            reason=f'Tier 2 code plugin tool {tool_name!r} requires explicit approval',
        )

    def _register_tools(self, inj_ctx: Context, service: CreatorModeService) -> None:
        tool_service = inj_ctx.get(TOOL_SERVICE)
        for definition, handler in _build_creator_tool_specs(service):
            disposer = tool_service.register(definition, handler)
            inj_ctx.scope.effect(disposer)
