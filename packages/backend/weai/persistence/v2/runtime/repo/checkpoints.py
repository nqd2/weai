"""Checkpoint persistence and resume validation for V2AgentRepository."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import (
    WeAICheckpoint,
    WeAIRun,
    WeAIRunBinding,
)

from .common import V2_ENGINE_TYPE, V2_ENGINE_VERSION, to_uuid


class V2CheckpointRepoMixin:
    """Monotonically versioned checkpoint persistence and cross-runtime rejection."""

    async def save_checkpoint(
        self,
        run_id: str | uuid.UUID,
        state_graph: dict[str, Any],
        memory_frame: dict[str, Any] | None = None,
        *,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAICheckpoint:
        """Saves a monotonically versioned V2 checkpoint in ar_checkpoints."""
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)
                binding = await db.get(WeAIRunBinding, r_uuid)

                max_ver = await db.scalar(
                    select(func.max(WeAICheckpoint.version)).where(WeAICheckpoint.run_id == r_uuid)
                )
                next_ver = int(max_ver or 0) + 1

                enriched_state = {
                    "schema_version": 2,
                    "engine_type": binding.engine_type if binding else V2_ENGINE_TYPE,
                    "engine_version": binding.engine_version if binding else V2_ENGINE_VERSION,
                    "run_id": str(r_uuid),
                    "conversation_id": str(run.conversation_id),
                    "tool_snapshot_hash": binding.tool_snapshot_hash if binding else None,
                    "skill_snapshot_hash": binding.skill_snapshot_hash if binding else None,
                    **dict(state_graph or {}),
                }
                cp = WeAICheckpoint(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    version=next_ver,
                    state_graph_json=enriched_state,
                    memory_frame_json=dict(memory_frame or {}),
                    created_at=utcnow(),
                )
                db.add(cp)
                await db.commit()
                return cp

    async def latest_checkpoint(self, run_id: str | uuid.UUID) -> WeAICheckpoint | None:
        r_uuid = to_uuid(run_id, "run")
        async with self._session_factory() as db:
            stmt = (
                select(WeAICheckpoint)
                .where(WeAICheckpoint.run_id == r_uuid)
                .order_by(WeAICheckpoint.version.desc())
                .limit(1)
            )
            res = await db.execute(stmt)
            return res.scalar_one_or_none()

    async def validate_checkpoint_for_resume(
        self,
        run_id: str | uuid.UUID,
        checkpoint_data: dict[str, Any] | WeAICheckpoint,
    ) -> dict[str, Any]:
        """Verifies a checkpoint belongs to this V2 run and rejects V1 or cross-runtime checkpoints."""
        r_uuid = to_uuid(run_id, "run")
        state = (
            checkpoint_data.state_graph_json
            if isinstance(checkpoint_data, WeAICheckpoint)
            else dict(checkpoint_data or {})
        )

        schema_ver = state.get("schema_version")
        engine_ver = state.get("engine_version") or (state.get("run_binding") or {}).get("engine_version")
        engine_type = state.get("engine_type") or (state.get("run_binding") or {}).get("engine_type")

        if schema_ver == 1 or engine_ver == "v1" or engine_ver != V2_ENGINE_VERSION:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "v1_checkpoint_rejected",
                    "message": "Cannot resume a V1 or mismatched engine version checkpoint on V2 runtime.",
                },
            )
        if engine_type and engine_type != V2_ENGINE_TYPE:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "cross_runtime_checkpoint_rejected",
                    "message": f"Cannot resume checkpoint from engine '{engine_type}' on '{V2_ENGINE_TYPE}'.",
                },
            )

        async with self._session_factory() as db:
            run = await db.get(WeAIRun, r_uuid)
            binding = await db.get(WeAIRunBinding, r_uuid)
            if run is None or binding is None:
                raise HTTPException(status_code=404, detail="Agent run not found.")

            cp_run_id = state.get("run_id") or (state.get("run_binding") or {}).get("engine_run_id")
            if cp_run_id and str(cp_run_id) != str(r_uuid):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "checkpoint_run_mismatch",
                        "message": "Checkpoint belongs to a different run_id.",
                    },
                )
            cp_tool_hash = state.get("tool_snapshot_hash")
            if cp_tool_hash and binding.tool_snapshot_hash and cp_tool_hash != binding.tool_snapshot_hash:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "runtime_snapshot_mismatch",
                        "message": "Checkpoint tool snapshot hash does not match frozen run binding.",
                    },
                )
            cp_skill_hash = state.get("skill_snapshot_hash")
            if cp_skill_hash and binding.skill_snapshot_hash and cp_skill_hash != binding.skill_snapshot_hash:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "runtime_snapshot_mismatch",
                        "message": "Checkpoint skill snapshot hash does not match frozen run binding.",
                    },
                )
        return state
