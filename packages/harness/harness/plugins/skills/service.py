from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.kernel.scope import EffectScope
from harness.plugins.skills.bundle import SkillError, _build_bundle_from_dir, _discover_skill_files, _SkillBundle
from harness.plugins.skills.config import SkillsConfig
from harness.seams.prompt import PROMPT_SERVICE, PromptSection, PromptService
from harness.seams.skills import SkillContext, SkillService, SkillSpec

if TYPE_CHECKING:
    from harness.kernel.context import Context


class SkillNotFoundError(SkillError, KeyError):
    """Raised when a requested skill or pinned version cannot be found."""


class SkillAccessError(SkillError, PermissionError):
    """Raised when an owner is not authorized to access a skill or escapes bundle bounds."""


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


assert isinstance(LocalSkillService(ctx=None, config=SkillsConfig()), SkillService)  # type: ignore[arg-type]
