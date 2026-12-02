"""Artifact capability seam for immutable content-addressed storage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from harness.kernel.service import ServiceKey
from harness.seams.types import ArtifactRef


@dataclass(frozen=True, slots=True)
class ArtifactTextSlice:
    """Bounded UTF-8-safe slice of a stored artifact."""

    artifact_id: str
    text: str
    offset: int
    next_offset: int
    total_bytes: int
    has_more: bool


@runtime_checkable
class ArtifactService(Protocol):
    """Owner-checked immutable content-addressed artifact store."""

    async def put_bytes(
        self,
        data: bytes,
        *,
        owner_id: str,
        content_type: str = 'application/octet-stream',
    ) -> ArtifactRef:
        """Persist raw bytes under an immutable SHA-256 digest."""
        ...

    async def put_text(
        self,
        text: str,
        *,
        owner_id: str,
        content_type: str = 'text/plain; charset=utf-8',
    ) -> ArtifactRef:
        """Persist UTF-8 text under an immutable SHA-256 digest."""
        ...

    async def get_ref(self, artifact_id: str, *, owner_id: str) -> ArtifactRef | None:
        """Return artifact metadata if owned by ``owner_id``."""
        ...

    async def read_bytes(self, artifact_id: str, *, owner_id: str) -> bytes:
        """Return raw artifact bytes after verifying ``owner_id`` ownership."""
        ...

    async def read_text_range(
        self,
        artifact_id: str,
        offset: int = 0,
        limit: int = 24_000,
        owner_id: str = '',
    ) -> ArtifactTextSlice:
        """Read a bounded UTF-8-safe range from an owner-verified artifact."""
        ...


ARTIFACT_SERVICE: ServiceKey[ArtifactService] = ServiceKey('artifact')
