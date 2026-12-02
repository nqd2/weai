"""Versioned skill registry and sandboxed skill execution capability seam."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey


@dataclass(frozen=True, slots=True)
class SkillSpec:
    """Immutable descriptor for a versioned skill."""

    skill_id: str
    name: str
    version: str
    description: str
    entrypoint: str | None = None
    permissions: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SkillContext:
    """Pinned skill snapshot and prompt instructions resolved for a run."""

    pinned_versions: Mapping[str, str] = field(default_factory=dict)
    instructions: str = ''
    active_skills: tuple[SkillSpec, ...] = ()


@runtime_checkable
class SkillService(Protocol):
    """Skill discovery, immutable version pinning, and sandboxed execution."""

    async def list_skills(self, *, owner_id: str) -> tuple[SkillSpec, ...]:
        """List skills visible to ``owner_id``."""
        ...

    async def get_skill(
        self,
        skill_id: str,
        *,
        version: str | None = None,
    ) -> SkillSpec | None:
        """Retrieve a specific or latest immutable skill version."""
        ...

    async def resolve_context(
        self,
        skill_ids: Sequence[str],
        *,
        owner_id: str,
    ) -> SkillContext:
        """Resolve instructions and pinned skill versions for a run."""
        ...

    async def execute_skill(
        self,
        skill_id: str,
        arguments: Mapping[str, Any],
        *,
        owner_id: str,
        version: str | None = None,
    ) -> Any:
        """Execute a skill in its configured sandbox."""
        ...


SKILL_SERVICE: ServiceKey[SkillService] = ServiceKey('skills')
