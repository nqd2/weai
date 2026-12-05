"""Conversation and run contract binding operations for V2AgentRepository."""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import (
    WeAIConversationEngineBinding,
    WeAIRun,
    WeAIRunBinding,
)

from .common import V2_ENGINE_TYPE, V2_ENGINE_VERSION, to_uuid


class V2BindingRepoMixin:
    """Immutable conversation engine binding and run contract snapshot freezing."""

    async def ensure_conversation_binding(
        self,
        conversation_id: str | uuid.UUID,
        *,
        engine_type: str = V2_ENGINE_TYPE,
        engine_version: str = V2_ENGINE_VERSION,
    ) -> WeAIConversationEngineBinding:
        """Pins a conversation to an immutable engine type and version (default v2)."""
        conv_uuid = to_uuid(conversation_id, "conversation")
        if engine_version == "v1":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "legacy_engine_rejected",
                    "message": "AgentRuntime V2 persistence rejects V1 engine bindings.",
                },
            )

        async with self._session_factory() as db:
            existing = await db.get(WeAIConversationEngineBinding, conv_uuid)
            if existing is not None:
                if existing.engine_type != engine_type or existing.engine_version != engine_version:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "conversation_engine_mismatch",
                            "message": (
                                f"Conversation {conv_uuid} is bound to "
                                f"{existing.engine_type}:{existing.engine_version} and cannot switch to "
                                f"{engine_type}:{engine_version}."
                            ),
                        },
                    )
                return existing

            binding = WeAIConversationEngineBinding(
                conversation_id=conv_uuid,
                engine_type=engine_type,
                engine_version=engine_version,
                bound_at=utcnow(),
            )
            db.add(binding)
            try:
                await db.commit()
                return binding
            except IntegrityError:
                await db.rollback()
                existing = await db.get(WeAIConversationEngineBinding, conv_uuid)
                if existing is not None:
                    if existing.engine_type != engine_type or existing.engine_version != engine_version:
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "conversation_engine_mismatch",
                                "message": "Conversation engine binding mismatch.",
                            },
                        )
                    return existing
                raise

    async def bind_run_contract(
        self,
        run_id: str | uuid.UUID,
        *,
        tool_contract_version: str,
        skill_snapshot_version: str,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIRunBinding:
        """Freezes or verifies tool and skill snapshot hashes on WeAIRunBinding."""
        r_uuid = to_uuid(run_id, "run")
        tool_hash = tool_contract_version.removeprefix("sha256:")[:64]
        skill_hash = skill_snapshot_version.removeprefix("sha256:")[:64]

        async with self._session_factory() as db:
            run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
            if run is None:
                raise HTTPException(status_code=404, detail="Agent run not found.")
            await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

            binding = await db.scalar(select(WeAIRunBinding).where(WeAIRunBinding.run_id == r_uuid).with_for_update())
            if binding is None:
                raise HTTPException(status_code=404, detail="Run binding not found.")

            conv = await db.get(WeAIConversationEngineBinding, run.conversation_id)
            if conv is None or conv.engine_type != binding.engine_type or conv.engine_version != binding.engine_version:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "runtime_binding_mismatch",
                        "message": "Run binding does not match conversation engine binding.",
                    },
                )

            if binding.tool_snapshot_hash in (None, "pending") and binding.skill_snapshot_hash in (None, "pending"):
                binding.tool_snapshot_hash = tool_hash
                binding.skill_snapshot_hash = skill_hash
                await db.commit()
                return binding

            if binding.tool_snapshot_hash != tool_hash or binding.skill_snapshot_hash != skill_hash:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "runtime_snapshot_mismatch",
                        "message": "Run contract snapshot hashes cannot change mid-run or across resume.",
                    },
                )
            return binding
