"""Progressive-disclosure SKILL.md runtime plugin providing SKILL_SERVICE."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from harness.kernel.scope import EffectScope
from harness.seams.prompt import PROMPT_SERVICE, PromptSection, PromptService
from harness.seams.skills import SKILL_SERVICE, SkillContext, SkillService, SkillSpec
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context

_SKILL_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')
_FRONTMATTER_RE = re.compile(r'\A\ufeff?\s*---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)', re.DOTALL)
_DEFAULT_MAX_RESOURCE_BYTES = 256 * 1024

SkillExecutorFn = Callable[[SkillSpec, Mapping[str, Any], str, Path | None], Awaitable[Any] | Any]


class SkillError(RuntimeError):
    """Base error for skill discovery, validation, and loading failures."""


class SkillNotFoundError(SkillError, KeyError):
    """Raised when a requested skill or pinned version cannot be found."""


class SkillAccessError(SkillError, PermissionError):
    """Raised when an owner is not authorized to access a skill or escapes bundle bounds."""


class SkillsConfigSchema(BaseModel):
    """Strict Pydantic schema for SkillsPlugin configuration."""

    model_config = ConfigDict(extra='forbid', arbitrary_types_allowed=True)

    roots: tuple[str, ...] = ()
    workspace_root: str | None = None
    include_prompt_catalog: bool = True
    register_load_tool: bool = True
    prompt_priority: int = 40
    max_resource_bytes: int = Field(default=_DEFAULT_MAX_RESOURCE_BYTES, ge=1024)


@dataclass(frozen=True, slots=True)
class SkillsConfig:
    """Runtime configuration for SkillsPlugin."""

    roots: tuple[str | Path, ...] = ()
    workspace_root: str | Path | None = None
    include_prompt_catalog: bool = True
    register_load_tool: bool = True
    prompt_priority: int = 40
    max_resource_bytes: int = _DEFAULT_MAX_RESOURCE_BYTES
    executor: SkillExecutorFn | None = None


def _resolve_config(config: Any) -> SkillsConfig:
    if config is None:
        return SkillsConfig()
    if isinstance(config, SkillsConfig):
        return config
    if isinstance(config, SkillsConfigSchema):
        return SkillsConfig(
            roots=config.roots,
            workspace_root=config.workspace_root,
            include_prompt_catalog=config.include_prompt_catalog,
            register_load_tool=config.register_load_tool,
            prompt_priority=config.prompt_priority,
            max_resource_bytes=config.max_resource_bytes,
        )
    if isinstance(config, Mapping):
        raw_roots = config.get('roots', config.get('skill_roots', ()))
        roots = tuple(raw_roots) if not isinstance(raw_roots, (str, Path)) else (raw_roots,)
        return SkillsConfig(
            roots=roots,
            workspace_root=config.get('workspace_root'),
            include_prompt_catalog=bool(config.get('include_prompt_catalog', True)),
            register_load_tool=bool(config.get('register_load_tool', True)),
            prompt_priority=int(config.get('prompt_priority', 40)),
            max_resource_bytes=int(config.get('max_resource_bytes', _DEFAULT_MAX_RESOURCE_BYTES)),
            executor=config.get('executor'),
        )
    raise TypeError(f'Unsupported SkillsPlugin config: {type(config).__name__}')


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ''
    if text[0] in ('"', "'") and text[-1:] == text[0] and len(text) >= 2:
        return text[1:-1]
    lowered = text.lower()
    if lowered == 'true':
        return True
    if lowered == 'false':
        return False
    if lowered in ('null', 'none', '~'):
        return None
    if text.startswith('[') and text.endswith(']'):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(',') if part.strip()]
    if re.fullmatch(r'-?\d+', text):
        return int(text)
    if re.fullmatch(r'-?\d+\.\d+', text):
        return float(text)
    return text


def _split_kv(line: str) -> tuple[str, str]:
    if ':' not in line:
        raise ValueError(f'Invalid frontmatter line (missing colon): {line!r}')
    key, value = line.split(':', 1)
    clean_key = _strip_quotes(key.strip())
    if not clean_key:
        raise ValueError(f'Empty frontmatter key in line: {line!r}')
    return clean_key, value.strip()


def _collect_nested_block(
    lines: list[str],
    start_idx: int,
    parent_indent: int,
) -> tuple[Any, int]:
    idx = start_idx
    items: list[Any] = []
    mapping: dict[str, Any] = {}
    mode: str | None = None

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            idx += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(' '))
        if indent <= parent_indent:
            break
        if stripped.startswith('- '):
            mode = mode or 'list'
            items.append(_parse_scalar(stripped[2:]))
            idx += 1
            continue
        mode = mode or 'dict'
        sub_key, sub_val = _split_kv(stripped)
        mapping[sub_key] = _parse_scalar(sub_val) if sub_val else ''
        idx += 1

    if mode == 'list':
        return items, idx
    if mode == 'dict':
        return mapping, idx
    return '', idx


def parse_frontmatter(markdown_text: str) -> tuple[dict[str, Any], str]:
    """Safely parse YAML-like or key-value frontmatter from SKILL.md without PyYAML."""
    match = _FRONTMATTER_RE.match(markdown_text)
    if match is None:
        return {}, markdown_text.strip()

    raw_header = match.group(1)
    body = markdown_text[match.end() :].strip()
    lines = raw_header.splitlines()
    data: dict[str, Any] = {}
    idx = 0

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            idx += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(' '))
        key, value_part = _split_kv(stripped)
        if value_part in ('|', '>'):
            block_lines: list[str] = []
            idx += 1
            while idx < len(lines):
                nxt = lines[idx]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip(' '))) <= indent:
                    break
                block_lines.append(nxt.strip())
                idx += 1
            joiner = '\n' if value_part == '|' else ' '
            data[key] = joiner.join(block_lines).strip()
            continue
        if value_part == '':
            nested, idx = _collect_nested_block(lines, idx + 1, indent)
            data[key] = nested
            continue
        data[key] = _parse_scalar(value_part)
        idx += 1

    return data, body


def _slugify(value: str) -> str:
    slug = re.sub(r'[^a-zA-Z0-9._-]+', '-', value.strip()).strip('-._')
    return slug or 'skill'


def _normalize_owners(frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
    raw_owners = frontmatter.get('owners', frontmatter.get('allowed_owners'))
    owner_id = frontmatter.get('owner_id')
    result: list[str] = []
    if isinstance(owner_id, str) and owner_id.strip():
        result.append(owner_id.strip())
    if isinstance(raw_owners, str) and raw_owners.strip():
        result.append(raw_owners.strip())
    elif isinstance(raw_owners, Sequence) and not isinstance(raw_owners, (str, bytes)):
        for item in raw_owners:
            if isinstance(item, str) and item.strip():
                result.append(item.strip())
    return tuple(dict.fromkeys(result))


def _normalize_permissions(frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
    raw = frontmatter.get('permissions', ())
    if isinstance(raw, str):
        return (raw.strip(),) if raw.strip() else ()
    if isinstance(raw, Sequence):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return ()


def _collect_bundle_files(bundle_dir: Path) -> dict[str, Path]:
    resolved_root = bundle_dir.resolve()
    files: dict[str, Path] = {}
    for candidate in sorted(bundle_dir.rglob('*')):
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            resolved_file = candidate.resolve()
            rel = resolved_file.relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
        files[rel] = resolved_file
    return files


def _compute_bundle_sha256(bundle_files: Mapping[str, Path], raw_skill_bytes: bytes) -> str:
    hasher = hashlib.sha256()
    if not bundle_files:
        hasher.update(b'SKILL.md\x00')
        hasher.update(raw_skill_bytes)
        return f'sha256:{hasher.hexdigest()}'
    for rel_path in sorted(bundle_files):
        hasher.update(rel_path.encode('utf-8'))
        hasher.update(b'\x00')
        hasher.update(bundle_files[rel_path].read_bytes())
        hasher.update(b'\x00')
    return f'sha256:{hasher.hexdigest()}'


def _default_description(frontmatter: Mapping[str, Any], body: str, name: str) -> str:
    raw_desc = frontmatter.get('description')
    if isinstance(raw_desc, str) and raw_desc.strip():
        return raw_desc.strip()
    for line in body.splitlines():
        clean = line.strip().lstrip('#').strip()
        if clean:
            return clean[:200]
    return f'Skill {name}'


@dataclass(frozen=True, slots=True)
class _SkillBundle:
    spec: SkillSpec
    body: str
    bundle_dir: Path | None
    resources: tuple[str, ...]
    allowed_owners: tuple[str, ...] = ()
    declared_version: str | None = None
    in_memory_resources: Mapping[str, str] = field(default_factory=dict)


def _build_bundle_from_dir(skill_md_path: Path) -> _SkillBundle:
    bundle_dir = skill_md_path.parent
    raw_bytes = skill_md_path.read_bytes()
    markdown = raw_bytes.decode('utf-8', errors='replace')
    frontmatter, body = parse_frontmatter(markdown)

    raw_id = str(frontmatter.get('skill_id') or frontmatter.get('id') or bundle_dir.name)
    skill_id = _slugify(raw_id)
    if not _SKILL_ID_RE.match(skill_id):
        raise SkillError(f'Invalid skill_id {skill_id!r} in {skill_md_path}')

    name = str(frontmatter.get('name') or skill_id)
    description = _default_description(frontmatter, body, name)
    declared_version = str(frontmatter['version']) if frontmatter.get('version') is not None else None
    entrypoint = str(frontmatter['entrypoint']) if frontmatter.get('entrypoint') is not None else None
    permissions = _normalize_permissions(frontmatter)
    allowed_owners = _normalize_owners(frontmatter)

    bundle_files = _collect_bundle_files(bundle_dir)
    snapshot_version = _compute_bundle_sha256(bundle_files, raw_bytes)
    resource_names = tuple(rel for rel in sorted(bundle_files) if rel != 'SKILL.md')

    extra_meta = dict(frontmatter.get('metadata')) if isinstance(frontmatter.get('metadata'), Mapping) else {}
    metadata: dict[str, Any] = {
        **extra_meta,
        'sha256': snapshot_version,
        'resources': resource_names,
        'bundle_dir': str(bundle_dir.resolve()),
    }
    if declared_version is not None:
        metadata['declared_version'] = declared_version
    if allowed_owners:
        metadata['allowed_owners'] = allowed_owners

    spec = SkillSpec(
        skill_id=skill_id,
        name=name,
        version=snapshot_version,
        description=description,
        entrypoint=entrypoint,
        permissions=permissions,
        metadata=metadata,
    )
    return _SkillBundle(
        spec=spec,
        body=body,
        bundle_dir=bundle_dir.resolve(),
        resources=resource_names,
        allowed_owners=allowed_owners,
        declared_version=declared_version,
    )


def build_in_memory_bundle(
    *,
    skill_id: str,
    name: str,
    description: str,
    instructions: str,
    version: str | None = None,
    permissions: Sequence[str] = (),
    resources: Mapping[str, str] | None = None,
    allowed_owners: Sequence[str] = (),
    metadata: Mapping[str, Any] | None = None,
) -> _SkillBundle:
    """Create a deterministic SHA-256-pinned in-memory skill bundle."""
    if not _SKILL_ID_RE.match(skill_id):
        raise SkillError(f'Invalid skill_id {skill_id!r}')
    res_map = {str(k): str(v) for k, v in (resources or {}).items()}
    hasher = hashlib.sha256()
    hasher.update(b'SKILL.md\x00')
    hasher.update(instructions.encode('utf-8'))
    for rel in sorted(res_map):
        hasher.update(b'\x00')
        hasher.update(rel.encode('utf-8'))
        hasher.update(b'\x00')
        hasher.update(res_map[rel].encode('utf-8'))
    snapshot_version = f'sha256:{hasher.hexdigest()}'

    owners_tuple = tuple(o.strip() for o in allowed_owners if o.strip())
    res_tuple = tuple(sorted(res_map))
    merged_meta: dict[str, Any] = dict(metadata or {})
    merged_meta['sha256'] = snapshot_version
    merged_meta['resources'] = res_tuple
    if version is not None:
        merged_meta['declared_version'] = version
    if owners_tuple:
        merged_meta['allowed_owners'] = owners_tuple

    spec = SkillSpec(
        skill_id=skill_id,
        name=name,
        version=snapshot_version,
        description=description,
        permissions=tuple(permissions),
        metadata=merged_meta,
    )
    return _SkillBundle(
        spec=spec,
        body=instructions.strip(),
        bundle_dir=None,
        resources=res_tuple,
        allowed_owners=owners_tuple,
        declared_version=version,
        in_memory_resources=res_map,
    )


def _discover_skill_files(roots: Sequence[Path]) -> list[Path]:
    found: list[Path] = []
    seen_dirs: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        if root.is_file() and root.name == 'SKILL.md':
            resolved_dir = root.parent.resolve()
            if resolved_dir not in seen_dirs:
                seen_dirs.add(resolved_dir)
                found.append(root)
            continue
        if not root.is_dir():
            continue
        for candidate in sorted(root.rglob('SKILL.md')):
            if candidate.is_symlink():
                continue
            resolved_dir = candidate.parent.resolve()
            if resolved_dir not in seen_dirs:
                seen_dirs.add(resolved_dir)
                found.append(candidate)
    return found


def _is_visible_to_owner(bundle: _SkillBundle, owner_id: str) -> bool:
    if not bundle.allowed_owners:
        return True
    return owner_id in bundle.allowed_owners


def _render_catalog_markdown(bundles: Sequence[_SkillBundle]) -> str:
    if not bundles:
        return ''
    lines = [
        'Skills use progressive disclosure. Only metadata is shown below; '
        'call `load_skill(skill_id=...)` to read full instructions or bundle resources on demand.',
    ]
    for bundle in bundles:
        spec = bundle.spec
        ver_short = spec.version[:19] if spec.version.startswith('sha256:') else spec.version
        lines.append(f'- `{spec.skill_id}` ({spec.name}, {ver_short}): {spec.description}')
    return '\n'.join(lines)


class LocalSkillService:
    """Progressive-disclosure SKILL.md runtime with immutable version archive and hot-reload."""

    def __init__(self, *, ctx: Context, config: SkillsConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._active: dict[str, _SkillBundle] = {}
        self._manual: dict[str, _SkillBundle] = {}
        self._versions: dict[str, dict[str, _SkillBundle]] = {}
        self._declared_aliases: dict[str, dict[str, str]] = {}
        self._catalog_scope: EffectScope | None = None
        self._prompt_disposer: Callable[[], None] | None = None

    def _resolved_roots(self) -> tuple[Path, ...]:
        base = Path(self._config.workspace_root).resolve() if self._config.workspace_root else None
        resolved: list[Path] = []
        for raw_root in self._config.roots:
            path = Path(raw_root)
            if not path.is_absolute() and base is not None:
                path = base / path
            resolved.append(path)
        return tuple(resolved)

    def _index_bundle(self, bundle: _SkillBundle) -> None:
        sid = bundle.spec.skill_id
        self._versions.setdefault(sid, {})[bundle.spec.version] = bundle
        if bundle.declared_version:
            self._declared_aliases.setdefault(sid, {})[bundle.declared_version] = bundle.spec.version

    def _scan_roots(self) -> dict[str, _SkillBundle]:
        discovered: dict[str, _SkillBundle] = {}
        for skill_md in _discover_skill_files(self._resolved_roots()):
            bundle = _build_bundle_from_dir(skill_md)
            discovered[bundle.spec.skill_id] = bundle
        return discovered

    def sync_prompt_catalog(self, scope: EffectScope, prompt_service: PromptService | None = None) -> None:
        """Register or refresh the concise skills catalog section in PromptService."""
        if not self._config.include_prompt_catalog:
            return
        target_prompt = prompt_service if prompt_service is not None else self._ctx.try_get(PROMPT_SERVICE)
        if target_prompt is None:
            return
        if self._prompt_disposer is not None:
            prev = self._prompt_disposer
            self._prompt_disposer = None
            prev()
        ordered = [self._active[sid] for sid in sorted(self._active)]
        content = _render_catalog_markdown(ordered)
        if not content:
            return
        disposer = target_prompt.register_section(
            PromptSection(
                section_id='skills_catalog',
                title='Available Skills',
                content=content,
                priority=self._config.prompt_priority,
                required=False,
            )
        )
        self._prompt_disposer = disposer
        scope.effect(disposer)

    async def reload(self) -> tuple[SkillSpec, ...]:
        """Rescan skill roots, dispose old catalog EffectScope, and rebind catalog."""
        scanned = self._scan_roots()
        merged = {**scanned, **self._manual}
        for bundle in merged.values():
            self._index_bundle(bundle)

        old_scope = self._catalog_scope
        self._catalog_scope = None
        if old_scope is not None:
            await old_scope.dispose()

        self._active = merged
        new_scope = self._ctx.scope.fork('skills-catalog')
        self._catalog_scope = new_scope
        self.sync_prompt_catalog(new_scope)
        await self._ctx.events.serial('skills/reloaded', {'skill_ids': tuple(sorted(self._active))})
        return tuple(self._active[sid].spec for sid in sorted(self._active))

    async def register_in_memory(self, bundle: _SkillBundle) -> SkillSpec:
        """Register or update a declarative in-memory skill and refresh prompt catalog."""
        self._manual[bundle.spec.skill_id] = bundle
        self._index_bundle(bundle)
        await self.reload()
        return bundle.spec

    def _lookup_bundle(self, skill_id: str, version: str | None = None) -> _SkillBundle | None:
        if version is None:
            return self._active.get(skill_id)
        by_ver = self._versions.get(skill_id, {})
        if version in by_ver:
            return by_ver[version]
        aliased = self._declared_aliases.get(skill_id, {}).get(version)
        if aliased is not None:
            return by_ver.get(aliased)
        return None

    async def list_skills(self, *, owner_id: str) -> tuple[SkillSpec, ...]:
        """List skills visible to ``owner_id``."""
        return tuple(
            self._active[sid].spec
            for sid in sorted(self._active)
            if _is_visible_to_owner(self._active[sid], owner_id)
        )

    async def get_skill(self, skill_id: str, *, version: str | None = None) -> SkillSpec | None:
        """Retrieve a specific or latest immutable skill version."""
        bundle = self._lookup_bundle(skill_id, version)
        return bundle.spec if bundle is not None else None

    async def compute_snapshot_version(
        self,
        skill_ids: Sequence[str] | None = None,
        *,
        owner_id: str,
    ) -> str:
        """Compute deterministic SHA-256 snapshot digest for pinned skills."""
        if skill_ids is None:
            target_ids = sorted(
                sid for sid, bundle in self._active.items() if _is_visible_to_owner(bundle, owner_id)
            )
        else:
            target_ids = list(skill_ids)
        ctx = await self.resolve_context(target_ids, owner_id=owner_id)
        hasher = hashlib.sha256()
        for sid in sorted(ctx.pinned_versions):
            hasher.update(sid.encode('utf-8'))
            hasher.update(b'=')
            hasher.update(ctx.pinned_versions[sid].encode('utf-8'))
            hasher.update(b'\n')
        return f'sha256:{hasher.hexdigest()}'

    async def resolve_context(
        self,
        skill_ids: Sequence[str],
        *,
        owner_id: str,
    ) -> SkillContext:
        """Resolve catalog instructions and SHA-256 pinned skill versions for a run."""
        pinned: dict[str, str] = {}
        active: list[SkillSpec] = []
        catalog_bundles: list[_SkillBundle] = []

        for sid in skill_ids:
            bundle = self._active.get(sid)
            if bundle is None:
                raise SkillNotFoundError(f'Unknown skill {sid!r}')
            if not _is_visible_to_owner(bundle, owner_id):
                raise SkillAccessError(f'Owner {owner_id!r} cannot access skill {sid!r}')
            pinned[sid] = bundle.spec.version
            active.append(bundle.spec)
            catalog_bundles.append(bundle)

        return SkillContext(
            pinned_versions=pinned,
            instructions=_render_catalog_markdown(catalog_bundles),
            active_skills=tuple(active),
        )

    async def load_skill(
        self,
        skill_id: str,
        *,
        owner_id: str,
        resource_path: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Load full SKILL.md instructions or a specific confined bundle resource on demand."""
        bundle = self._lookup_bundle(skill_id, version)
        if bundle is None:
            raise SkillNotFoundError(f'Skill {skill_id!r} (version={version!r}) not found')
        if not _is_visible_to_owner(bundle, owner_id):
            raise SkillAccessError(f'Owner {owner_id!r} cannot access skill {skill_id!r}')

        if resource_path is not None:
            content = self._read_confined_resource(bundle, resource_path)
            return {
                'skill_id': bundle.spec.skill_id,
                'version': bundle.spec.version,
                'resource_path': resource_path,
                'content': content,
            }

        return {
            'skill_id': bundle.spec.skill_id,
            'name': bundle.spec.name,
            'version': bundle.spec.version,
            'description': bundle.spec.description,
            'permissions': list(bundle.spec.permissions),
            'resources': list(bundle.resources),
            'instructions': bundle.body,
            'metadata': dict(bundle.spec.metadata),
        }

    def _read_confined_resource(self, bundle: _SkillBundle, resource_path: str) -> str:
        clean_rel = resource_path.strip().replace('\\', '/')
        if not clean_rel or clean_rel.startswith('/') or '..' in Path(clean_rel).parts:
            raise SkillAccessError(f'Invalid skill resource path {resource_path!r}')
        if bundle.bundle_dir is None:
            if clean_rel not in bundle.in_memory_resources:
                raise SkillNotFoundError(f'Resource {clean_rel!r} not found in skill {bundle.spec.skill_id!r}')
            return bundle.in_memory_resources[clean_rel]

        target = bundle.bundle_dir / clean_rel
        if target.is_symlink():
            raise SkillAccessError(f'Symlink resource {resource_path!r} is forbidden')
        try:
            resolved = target.resolve(strict=True)
            resolved.relative_to(bundle.bundle_dir)
        except (OSError, ValueError) as exc:
            raise SkillAccessError(f'Resource path {resource_path!r} escapes bundle or does not exist') from exc
        if not resolved.is_file():
            raise SkillNotFoundError(f'Resource {resource_path!r} is not a file')
        raw = resolved.read_bytes()
        if len(raw) > self._config.max_resource_bytes:
            raise SkillError(f'Resource {resource_path!r} exceeds {self._config.max_resource_bytes} bytes')
        return raw.decode('utf-8', errors='replace')

    async def execute_skill(
        self,
        skill_id: str,
        arguments: Mapping[str, Any],
        *,
        owner_id: str,
        version: str | None = None,
    ) -> Any:
        """Execute a skill entrypoint in its configured sandbox, or return loaded instructions."""
        bundle = self._lookup_bundle(skill_id, version)
        if bundle is None:
            raise SkillNotFoundError(f'Skill {skill_id!r} (version={version!r}) not found')
        if not _is_visible_to_owner(bundle, owner_id):
            raise SkillAccessError(f'Owner {owner_id!r} cannot access skill {skill_id!r}')

        if bundle.spec.entrypoint is None or arguments.get('mode') == 'load':
            return await self.load_skill(
                skill_id,
                owner_id=owner_id,
                resource_path=arguments.get('resource_path'),
                version=version,
            )

        if self._config.executor is None:
            raise PermissionError(
                f'Skill {skill_id!r} declares entrypoint {bundle.spec.entrypoint!r} '
                'but no sandboxed executor is configured'
            )

        result = self._config.executor(bundle.spec, arguments, owner_id, bundle.bundle_dir)
        if hasattr(result, '__await__'):
            return await result
        return result


class SkillsPlugin:
    """Plugin providing progressive-disclosure SKILL_SERVICE, catalog prompt injection, and load_skill tool."""

    name: str = 'skills'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount LocalSkillService, scan skill roots, and bind PromptService/ToolService reactively."""
        resolved = _resolve_config(config)
        service = LocalSkillService(ctx=ctx, config=resolved)
        ctx.provide(SKILL_SERVICE, service)
        await service.reload()

        if resolved.include_prompt_catalog:
            ctx.inject(
                [PROMPT_SERVICE],
                lambda inj_ctx: service.sync_prompt_catalog(inj_ctx.scope, inj_ctx.get(PROMPT_SERVICE)),
            )
        if resolved.register_load_tool:
            ctx.inject([TOOL_SERVICE], lambda inj_ctx: self._attach_tools(inj_ctx, service))

    def _attach_tools(self, inj_ctx: Context, service: LocalSkillService) -> None:
        tool_service = inj_ctx.get(TOOL_SERVICE)

        async def _load_skill_tool(arguments: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> dict[str, Any]:
            skill_id = str(arguments.get('skill_id', '')).strip()
            if not skill_id:
                raise ValueError('skill_id is required')
            raw_resource = arguments.get('resource_path')
            resource_path = str(raw_resource) if raw_resource is not None else None
            raw_version = arguments.get('version')
            version = str(raw_version) if raw_version is not None else None
            return await service.load_skill(
                skill_id,
                owner_id=tool_ctx.principal.user_id,
                resource_path=resource_path,
                version=version,
            )

        disposer = tool_service.register(
            ToolDefinition(
                name='load_skill',
                description='Load full SKILL.md instructions or a bundle resource file for an available skill.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'skill_id': {'type': 'string', 'description': 'Identifier of the skill to load.'},
                        'resource_path': {
                            'type': 'string',
                            'description': 'Optional relative path to a resource file inside the skill bundle.',
                        },
                        'version': {
                            'type': 'string',
                            'description': 'Optional pinned SHA-256 or declared version of the skill.',
                        },
                    },
                    'required': ['skill_id'],
                },
                read_only=True,
                idempotent=True,
                requires_approval=False,
            ),
            _load_skill_tool,
        )
        inj_ctx.scope.effect(disposer)


assert isinstance(LocalSkillService(ctx=None, config=SkillsConfig()), SkillService)  # type: ignore[arg-type]
