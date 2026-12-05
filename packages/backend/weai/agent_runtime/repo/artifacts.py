"""Artifact metadata persistence for AgentRepository."""

from __future__ import annotations

from sqlalchemy import select

from ..models import AgentArtifact


class ArtifactRepoMixin:
    """Durable artifact record storage and owner-scoped lookup."""

    async def record_artifact(self, artifact: AgentArtifact) -> AgentArtifact:
        async with self._session_factory() as db:
            db.add(artifact)
            await db.commit()
            await db.refresh(artifact)
            return artifact

    async def get_artifact(self, artifact_id: str, *, owner_id: str) -> AgentArtifact | None:
        async with self._session_factory() as db:
            return await db.scalar(
                select(AgentArtifact).where(AgentArtifact.id == artifact_id, AgentArtifact.owner_id == owner_id)
            )
