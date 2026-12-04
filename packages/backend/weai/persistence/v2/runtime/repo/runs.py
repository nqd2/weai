"""Run creation, status updates, cancellation, artifacts, and snapshots for V2AgentRepository."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from weai.agent_runtime.contracts import compute_run_snapshot_versions
from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import (
    WeAIAgentArtifact,
    WeAICheckpoint,
    WeAIExecutionLease,
    WeAIRun,
    WeAIRunBinding,
    WeAIRunEvent,
    WeAIToolInvocation,
)

from .common import V2_ENGINE_TYPE, V2_ENGINE_VERSION, _same_json_value, to_uuid


class V2RunRepoMixin:
    """Run creation, artifact persistence, status transitions, cancellation, and status snapshots."""

    async def create_run(
        self,
        conversation_id: str | uuid.UUID,
        owner_id: str,
        request_payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        engine_type: str = V2_ENGINE_TYPE,
        engine_version: str = V2_ENGINE_VERSION,
        tool_snapshot_hash: str | None = None,
        skill_snapshot_hash: str | None = None,
        chat_message_id: str | None = None,
        user_message_id: str | None = None,
        model_id: str | None = None,
    ) -> tuple[WeAIRun, WeAIRunBinding, bool]:
        """Creates or idempotently returns a V2 run and its immutable run binding.

        Returns (run, run_binding, is_idempotent_replay).
        """
        conv_binding = await self.ensure_conversation_binding(
            conversation_id,
            engine_type=engine_type,
            engine_version=engine_version,
        )
        conv_uuid = conv_binding.conversation_id

        if tool_snapshot_hash is None or skill_snapshot_hash is None:
            computed_tool, computed_skill = compute_run_snapshot_versions(request_payload)
            tool_snapshot_hash = tool_snapshot_hash or computed_tool.removeprefix("sha256:")
            skill_snapshot_hash = skill_snapshot_hash or computed_skill.removeprefix("sha256:")

        envelope_payload = {
            "payload": request_payload,
            "_meta": {
                "idempotency_key": idempotency_key,
                "chat_message_id": chat_message_id,
                "user_message_id": user_message_id,
                "model_id": model_id,
                "cancel_requested": False,
            },
        }

        async with self._session_factory() as db:
            if idempotency_key:
                stmt_existing = (
                    select(WeAIRun)
                    .where(
                        WeAIRun.conversation_id == conv_uuid,
                        WeAIRun.owner_id == owner_id,
                    )
                    .order_by(WeAIRun.created_at.desc())
                )
                res_existing = await db.execute(stmt_existing)
                for candidate in res_existing.scalars().all():
                    cand_meta = (candidate.request_payload or {}).get("_meta") or {}
                    if cand_meta.get("idempotency_key") == idempotency_key:
                        cand_body = (candidate.request_payload or {}).get("payload")
                        if not _same_json_value(cand_body, request_payload):
                            raise HTTPException(
                                status_code=409,
                                detail={
                                    "code": "idempotency_key_reused",
                                    "message": "Idempotency key was already used with a different request payload.",
                                },
                            )
                        binding = await db.get(WeAIRunBinding, candidate.id)
                        assert binding is not None
                        return candidate, binding, True

            run_id = (
                to_uuid(f"{conv_uuid}:{owner_id}:{idempotency_key}", "run")
                if idempotency_key
                else uuid.uuid4()
            )
            now = utcnow()
            run = WeAIRun(
                id=run_id,
                conversation_id=conv_uuid,
                owner_id=owner_id,
                status="pending",
                current_turn=1,
                next_event_sequence=2,
                request_payload=envelope_payload,
                error_json=None,
                created_at=now,
                updated_at=now,
            )
            binding = WeAIRunBinding(
                run_id=run_id,
                conversation_id=conv_uuid,
                engine_type=conv_binding.engine_type,
                engine_version=conv_binding.engine_version,
                tool_snapshot_hash=tool_snapshot_hash[:64] if tool_snapshot_hash else None,
                skill_snapshot_hash=skill_snapshot_hash[:64] if skill_snapshot_hash else None,
                created_at=now,
            )
            initial_event = WeAIRunEvent(
                id=uuid.uuid4(),
                run_id=run_id,
                sequence=1,
                event_type="run.queued",
                payload_json={
                    "run_id": str(run_id),
                    "conversation_id": str(conv_uuid),
                    "status": "pending",
                    "engine_type": conv_binding.engine_type,
                    "engine_version": conv_binding.engine_version,
                },
                created_at=now,
            )
            db.add(run)
            db.add(binding)
            db.add(initial_event)
            try:
                await db.commit()
                return run, binding, False
            except IntegrityError:
                await db.rollback()
                existing_run = await db.get(WeAIRun, run_id)
                if existing_run is not None:
                    cand_body = (existing_run.request_payload or {}).get("payload")
                    if not _same_json_value(cand_body, request_payload):
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "idempotency_key_reused",
                                "message": "Idempotency key was already used with a different request payload.",
                            },
                        )
                    existing_binding = await db.get(WeAIRunBinding, existing_run.id)
                    assert existing_binding is not None
                    return existing_run, existing_binding, True
                raise

    async def store_agent_artifact(
        self,
        run_id: str | uuid.UUID,
        *,
        artifact_name: str,
        content_type: str,
        raw_bytes: bytes,
        bounded_excerpt: str,
        storage_key: str | None = None,
    ) -> WeAIAgentArtifact:
        """Persists large tool output metadata in ar_agent_artifacts."""
        r_uuid = to_uuid(run_id, "run")
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        art_id = uuid.uuid4()
        async with self._session_factory() as db:
            artifact = WeAIAgentArtifact(
                id=art_id,
                run_id=r_uuid,
                artifact_name=artifact_name[:255],
                content_type=content_type[:128],
                byte_size=len(raw_bytes),
                checksum_sha256=sha256_hex,
                storage_key=storage_key or f"v2/agent-artifacts/{r_uuid}/{art_id}",
                bounded_excerpt=bounded_excerpt,
                created_at=utcnow(),
            )
            db.add(artifact)
            await db.commit()
            return artifact

    async def set_run_status(
        self,
        run_id: str | uuid.UUID,
        status: str,
        *,
        event_type: str | None = None,
        payload: dict[str, Any] | None = None,
        error_json: dict[str, Any] | None = None,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIRun:
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")
                await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)

                now = utcnow()
                run.status = status
                run.updated_at = now
                if error_json is not None:
                    run.error_json = error_json
                if status in ("completed", "failed", "cancelled"):
                    run.completed_at = now
                    lease = await db.get(WeAIExecutionLease, r_uuid)
                    if lease is not None:
                        lease.expires_at = now

                if event_type:
                    seq = int(run.next_event_sequence)
                    run.next_event_sequence = seq + 1
                    ev = WeAIRunEvent(
                        id=uuid.uuid4(),
                        run_id=r_uuid,
                        sequence=seq,
                        event_type=event_type,
                        payload_json=dict(payload or {"run_id": str(r_uuid), "status": status}),
                        created_at=now,
                    )
                    db.add(ev)

                await db.commit()
                return run

    async def request_cancel_run(
        self,
        run_id: str | uuid.UUID,
        *,
        owner_id: str,
        idempotency_key: str | None = None,
    ) -> WeAIRun:
        """Idempotently requests or completes run cancellation while preserving unknown tool outcomes."""
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(
                    select(WeAIRun).where(WeAIRun.id == r_uuid, WeAIRun.owner_id == owner_id).with_for_update()
                )
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")

                req_payload = dict(run.request_payload or {})
                meta = dict(req_payload.get("_meta") or {})
                already_requested = bool(meta.get("cancel_requested"))
                meta["cancel_requested"] = True
                if idempotency_key:
                    meta["cancel_idempotency_key"] = idempotency_key
                req_payload["_meta"] = meta
                run.request_payload = req_payload

                now = utcnow()
                if not already_requested:
                    seq = int(run.next_event_sequence)
                    run.next_event_sequence = seq + 1
                    db.add(
                        WeAIRunEvent(
                            id=uuid.uuid4(),
                            run_id=r_uuid,
                            sequence=seq,
                            event_type="run.cancel_requested",
                            payload_json={"run_id": str(r_uuid), "owner_id": owner_id},
                            created_at=now,
                        )
                    )

                # Check if any tool invocation has unknown outcome (never discard unknown external outcomes!)
                quarantined = await db.scalar(
                    select(func.count())
                    .select_from(WeAIToolInvocation)
                    .where(
                        WeAIToolInvocation.run_id == r_uuid,
                        (WeAIToolInvocation.quarantined.is_(True)) | (WeAIToolInvocation.status == "unknown"),
                    )
                )
                if quarantined and quarantined > 0:
                    run.status = "paused"
                elif run.status in ("pending", "waiting_approval", "interrupted"):
                    run.status = "cancelled"
                    run.completed_at = now
                    seq2 = int(run.next_event_sequence)
                    run.next_event_sequence = seq2 + 1
                    db.add(
                        WeAIRunEvent(
                            id=uuid.uuid4(),
                            run_id=r_uuid,
                            sequence=seq2,
                            event_type="run.cancelled",
                            payload_json={"run_id": str(r_uuid)},
                            created_at=now,
                        )
                    )

                run.updated_at = now
                await db.commit()
                return run

    async def get_run_status(self, run_id: str | uuid.UUID, *, owner_id: str) -> dict[str, Any] | None:
        """Returns owner-scoped status snapshot with latest sequence, binding, and quarantine flags."""
        r_uuid = to_uuid(run_id, "run")
        async with self._session_factory() as db:
            run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid, WeAIRun.owner_id == owner_id))
            if run is None:
                return None
            binding = await db.get(WeAIRunBinding, r_uuid)
            lease = await db.get(WeAIExecutionLease, r_uuid)
            cp = await db.scalar(
                select(WeAICheckpoint)
                .where(WeAICheckpoint.run_id == r_uuid)
                .order_by(WeAICheckpoint.version.desc())
                .limit(1)
            )
            quarantined_tools = list(
                (
                    await db.scalars(
                        select(WeAIToolInvocation).where(
                            WeAIToolInvocation.run_id == r_uuid,
                            (WeAIToolInvocation.quarantined.is_(True)) | (WeAIToolInvocation.status == "unknown"),
                        )
                    )
                ).all()
            )
            meta = (run.request_payload or {}).get("_meta") or {}

            return {
                "run_id": str(run.id),
                "turn_id": str(run.id),
                "conversation_id": str(run.conversation_id),
                "owner_id": run.owner_id,
                "status": run.status,
                "current_turn": int(run.current_turn),
                "latest_sequence": max(0, int(run.next_event_sequence) - 1),
                "cancel_requested": bool(meta.get("cancel_requested", False)),
                "fencing_token": int(lease.fencing_token) if lease else 0,
                "worker_id": lease.worker_id if lease else None,
                "latest_checkpoint_version": int(cp.version) if cp else None,
                "quarantined": len(quarantined_tools) > 0,
                "quarantined_calls": [
                    {
                        "call_id": qt.call_id,
                        "tool_name": qt.tool_name,
                        "reason": qt.quarantine_reason,
                    }
                    for qt in quarantined_tools
                ],
                "run_binding": {
                    "engine_type": binding.engine_type if binding else V2_ENGINE_TYPE,
                    "engine_version": binding.engine_version if binding else V2_ENGINE_VERSION,
                    "engine_run_id": str(run.id),
                    "engine_thread_id": str(run.conversation_id),
                    "tool_snapshot_hash": binding.tool_snapshot_hash if binding else None,
                    "skill_snapshot_hash": binding.skill_snapshot_hash if binding else None,
                },
            }
