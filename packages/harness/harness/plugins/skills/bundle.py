from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.plugins.skills.frontmatter import parse_frontmatter
from harness.seams.skills import SkillSpec

_SKILL_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')


class SkillError(RuntimeError):
    """Base error for skill discovery, validation, and loading failures."""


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
