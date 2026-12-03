"""ArtifactService adapter over WeAI's AgentArtifactStore."""

from __future__ import annotations

import hashlib

from fastapi import HTTPException
from harness.seams.artifacts import ArtifactService, ArtifactTextSlice
from harness.seams.types import ArtifactRef

from ...artifacts import AgentArtifactStore
from .mappers import _utc


class WeAIArtifactStoreAdapter(ArtifactService):
    """ArtifactService adapter over WeAI's AgentArtifactStore."""

    def __init__(self, store: AgentArtifactStore) -> None:
        self._store = store

    async def put_bytes(
        self,
        data: bytes,
        *,
        owner_id: str,
        content_type: str = 'application/octet-stream',
    ) -> ArtifactRef:
        art = await self._store.put(owner_id, 'artifact', data, content_type)
        return ArtifactRef(
            artifact_id=art.id,
            sha256=art.sha256,
            size_bytes=art.size_bytes,
            owner_id=art.owner_id,
            content_type=art.mime_type,
            created_at=_utc(art.created_at),
        )

    async def put_text(
        self,
        text: str,
        *,
        owner_id: str,
        content_type: str = 'text/plain; charset=utf-8',
    ) -> ArtifactRef:
        return await self.put_bytes(text.encode('utf-8'), owner_id=owner_id, content_type=content_type)

    async def get_ref(self, artifact_id: str, *, owner_id: str) -> ArtifactRef | None:
        art = await self._store.repository.get_artifact(artifact_id, owner_id=owner_id)
        if art is None:
            return None
        return ArtifactRef(
            artifact_id=art.id,
            sha256=art.sha256,
            size_bytes=art.size_bytes,
            owner_id=art.owner_id,
            content_type=art.mime_type,
            created_at=_utc(art.created_at),
        )

    async def read_bytes(self, artifact_id: str, *, owner_id: str) -> bytes:
        data = await self._store.read(owner_id, artifact_id)
        art = await self._store.repository.get_artifact(artifact_id, owner_id=owner_id)
        if art is not None and hashlib.sha256(data).hexdigest() != art.sha256:
            raise HTTPException(status_code=500, detail={'code': 'artifact_checksum_mismatch'})
        return data

    async def read_text_range(
        self,
        artifact_id: str,
        offset: int = 0,
        limit: int = 24_000,
        owner_id: str = '',
    ) -> ArtifactTextSlice:
        text, start, end, total_bytes = await self._store.read_text_range(
            owner_id, artifact_id, offset=offset, length=limit
        )
        return ArtifactTextSlice(
            artifact_id=artifact_id,
            text=text,
            offset=start,
            next_offset=end,
            total_bytes=total_bytes,
            has_more=end < total_bytes,
        )


assert isinstance(WeAIArtifactStoreAdapter(None), ArtifactService)  # type: ignore[arg-type]
