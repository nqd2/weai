"""Tier 1 declarative profile patches, skills, MCP server registration, and confined file IO."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, PluginEntry, ResolvedConfig
from harness.kernel.scope import ForkScope
from harness.plugins.creator_mode.introspection import redact_mapping
from harness.plugins.creator_mode.schemas import (
    _SKILL_ID_RE,
    CreatorModeError,
    DeclarativeProfilePatchSchema,
    DeclarativeSkillSchema,
)
from harness.plugins.mcp_bridge.config import McpServerConfigSchema
from harness.plugins.skills.bundle import build_in_memory_bundle
from harness.plugins.skills.service import LocalSkillService
from harness.seams.mcp import MCP_SERVICE
from harness.seams.skills import SKILL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


def atomic_write_text(target: Path, text: str) -> None:
    """Atomically write UTF-8 text to target via temporary file + replace."""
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


def resolve_confined_subdir(base_dir: Path, name: str, *, pattern: re.Pattern[str]) -> Path:
    """Validate identifier name and resolve subdirectory strictly within base_dir."""
    if not pattern.match(name):
        raise ValueError(f'Invalid plugin/skill identifier {name!r}')
    resolved_base = base_dir.resolve()
    target = (resolved_base / name).resolve()
    try:
        target.relative_to(resolved_base)
    except ValueError as exc:
        raise PermissionError(f'Path escapes directory {resolved_base}: {name!r}') from exc
    return target


def resolve_confined_file(bundle_dir: Path, rel_path: str) -> Path:
    """Validate relative resource path and resolve it strictly within bundle_dir."""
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


def format_skill_markdown(spec: DeclarativeSkillSchema) -> str:
    """Serialize a DeclarativeSkillSchema into SKILL.md frontmatter + body."""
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


def validate_patch_entries(
    registry: ConfigRegistry,
    entries: Sequence[PluginEntry],
    *,
    resolved_cfg: ResolvedConfig | None,
    allow_code_plugins: bool,
) -> list[tuple[PluginEntry, Any, Any]]:
    """Validate declarative plugin entries against the ConfigRegistry."""
    layer = PatchLayer(layer='runtime_overlay', name='creator-patch', plugins=list(entries))
    resolved = ResolvedConfig(
        profile_name=resolved_cfg.profile_name if resolved_cfg else 'dynamic',
        execution_mode=resolved_cfg.execution_mode if resolved_cfg else 'read-only',
        allow_code_plugins=allow_code_plugins,
        plugins=tuple(layer.plugins),
    )
    return registry.validate_resolved(resolved)


async def apply_profile_patch(
    *,
    ctx: Context,
    dest: Context,
    registry: ConfigRegistry | None,
    resolved_cfg: ResolvedConfig | None,
    allow_code_plugins: bool,
    mounted_forks: dict[tuple[int, str], tuple[ForkScope, Any]],
    applied_patches: list[dict[str, Any]],
    raw_patch: Mapping[str, Any] | DeclarativeProfilePatchSchema,
) -> dict[str, Any]:
    """Tier 1: validate a declarative profile patch and hot-apply/reload onto target Context."""
    schema = (
        raw_patch
        if isinstance(raw_patch, DeclarativeProfilePatchSchema)
        else DeclarativeProfilePatchSchema.model_validate(dict(raw_patch))
    )
    if schema.allow_code_plugins is True and not allow_code_plugins:
        raise PermissionError('Cannot enable allow_code_plugins via declarative profile patch')

    mounted_entries: list[str] = []
    if schema.plugins:
        if registry is None:
            raise CreatorModeError('Cannot mount declarative plugin entries without a ConfigRegistry')
        validated_entries = validate_patch_entries(
            registry,
            schema.plugins,
            resolved_cfg=resolved_cfg,
            allow_code_plugins=allow_code_plugins,
        )
        for entry, plugin_obj, parsed_cfg in validated_entries:
            key = (id(dest), entry.entry_id)
            existing = mounted_forks.get(key)
            if existing is not None and not existing[0].disposed:
                await existing[0].update(parsed_cfg)
                mounted_forks[key] = (existing[0], parsed_cfg)
            elif entry.enabled:
                fork = await dest.plugin(plugin_obj, parsed_cfg, entry_id=entry.entry_id)
                mounted_forks[key] = (fork, parsed_cfg)
            mounted_entries.append(entry.entry_id)

    patch_record = {
        'name': schema.name,
        'layer': schema.layer,
        'target_scope': dest.scope_level,
        'entries': mounted_entries,
        'settings': redact_mapping(schema.settings),
    }
    applied_patches.append(patch_record)
    await ctx.events.serial('creator/profile_patch_applied', patch_record)
    return patch_record


async def register_declarative_skill(
    *,
    ctx: Context,
    skills_root: Path,
    raw_skill: Mapping[str, Any] | DeclarativeSkillSchema,
) -> dict[str, Any]:
    """Tier 1: validate a declarative SKILL.md bundle, persist or register, and hot-reload SKILL_SERVICE."""
    schema = (
        raw_skill
        if isinstance(raw_skill, DeclarativeSkillSchema)
        else DeclarativeSkillSchema.model_validate(dict(raw_skill))
    )
    skill_service = ctx.try_get(SKILL_SERVICE)
    if skill_service is None:
        raise CreatorModeError('SKILL_SERVICE is not mounted')

    skill_md = format_skill_markdown(schema)
    bundle_dir: Path | None = None
    if schema.write_to_disk:
        bundle_dir = resolve_confined_subdir(skills_root, schema.skill_id, pattern=_SKILL_ID_RE)
        atomic_write_text(bundle_dir / 'SKILL.md', skill_md)
        for rel_path, content in schema.resources.items():
            res_file = resolve_confined_file(bundle_dir, rel_path)
            atomic_write_text(res_file, content)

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
    *,
    ctx: Context,
    raw_server: Mapping[str, Any] | McpServerConfigSchema,
) -> dict[str, Any]:
    """Tier 1: validate MCP server config via Pydantic and mount/reload its ForkScope."""
    schema = (
        raw_server
        if isinstance(raw_server, McpServerConfigSchema)
        else McpServerConfigSchema.model_validate(dict(raw_server))
    )
    mcp_service = ctx.try_get(MCP_SERVICE)
    if mcp_service is None or not hasattr(mcp_service, 'reload_server'):
        raise CreatorModeError('MCP_SERVICE with dynamic ForkScope lifecycle is not mounted')
    server_cfg = schema.to_dataclass()
    fork = await mcp_service.reload_server(server_cfg.server_id, server_cfg)
    return {
        'server_id': server_cfg.server_id,
        'fork_name': fork.name,
        'active': fork.active,
    }
