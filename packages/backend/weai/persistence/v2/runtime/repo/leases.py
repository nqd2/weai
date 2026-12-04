"""Execution lease acquisition, fencing verification, heartbeat, and recovery for V2AgentRepository."""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from weai.persistence.v2.models.base import utcnow
from weai.persistence.v2.models.runtime import (
    WeAIConversationEngineBinding,
    WeAIExecutionLease,
    WeAIRun,
    WeAIRunBinding,
    WeAIRunEvent,
    WeAIToolInvocation,
)

from .common import FencingTokenMismatchError, V2_ENGINE_VERSION, _ensure_aware, to_uuid


class V2LeaseRepoMixin:
    """Monotonic fencing tokens, worker lease claiming, heartbeats, and lease expiry recovery."""

    async def _verify_fencing(
        self,
        db: AsyncSession,
        run: WeAIRun,
        *,
        worker_id: str | None = None,
        fencing_token: int | None = None,
    ) -> WeAIExecutionLease | None:
        if worker_id is None and fencing_token is None:
            return await db.get(WeAIExecutionLease, run.id)

        lease = await db.get(WeAIExecutionLease, run.id)
        if lease is None:
            raise FencingTokenMismatchError("No active execution lease exists for this run.")
        if fencing_token is not None and lease.fencing_token != int(fencing_token):
            raise FencingTokenMismatchError(
                {
                    "code": "fencing_token_mismatch",
                    "message": f"Stale fencing token {fencing_token} (current is {lease.fencing_token}).",
                    "provided_token": fencing_token,
                    "active_token": lease.fencing_token,
                }
            )
        if worker_id is not None and lease.worker_id != worker_id:
            raise FencingTokenMismatchError(
                {
                    "code": "worker_ownership_mismatch",
                    "message": f"Run lease is owned by '{lease.worker_id}', not '{worker_id}'.",
                }
            )
        now = utcnow()
        exp = _ensure_aware(lease.expires_at)
        if exp is not None and exp <= now:
            raise FencingTokenMismatchError(
                {
                    "code": "lease_expired",
                    "message": "Execution lease has expired.",
                }
            )
        if run.status != "running":
            raise FencingTokenMismatchError(
                {
                    "code": "run_not_running",
                    "message": f"Run is in state '{run.status}', not 'running'.",
                }
            )
        return lease

    async def claim_run(
        self,
        run_id: str | uuid.UUID,
        worker_id: str,
        *,
        lease_seconds: int = 60,
    ) -> tuple[WeAIRun, WeAIExecutionLease]:
        """Acquires or re-acquires execution lease with monotonically increasing fencing_token."""
        r_uuid = to_uuid(run_id, "run")
        async with self._lock_for_run(r_uuid):
            async with self._session_factory() as db:
                run = await db.scalar(select(WeAIRun).where(WeAIRun.id == r_uuid).with_for_update())
                if run is None:
                    raise HTTPException(status_code=404, detail="Agent run not found.")

                conv = await db.get(WeAIConversationEngineBinding, run.conversation_id)
                binding = await db.get(WeAIRunBinding, run.id)
                if (
                    conv is None
                    or binding is None
                    or conv.engine_type != binding.engine_type
                    or conv.engine_version != binding.engine_version
                    or binding.engine_version != V2_ENGINE_VERSION
                ):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "runtime_binding_mismatch",
                            "message": "Run binding or engine version mismatch prevents claiming run.",
                        },
                    )

                quarantined_count = await db.scalar(
                    select(func.count())
                    .select_from(WeAIToolInvocation)
                    .where(
                        WeAIToolInvocation.run_id == r_uuid,
                        (WeAIToolInvocation.quarantined.is_(True)) | (WeAIToolInvocation.status == "unknown"),
                    )
                )
                if quarantined_count and quarantined_count > 0:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "quarantine_active",
                            "message": "An unknown external tool outcome is quarantined and blocks execution until reconciled.",
                        },
                    )

                now = utcnow()
                lease = await db.scalar(
                    select(WeAIExecutionLease).where(WeAIExecutionLease.run_id == r_uuid).with_for_update()
                )

                if run.status == "running" and lease is not None:
                    exp = _ensure_aware(lease.expires_at)
                    if exp is not None and exp > now and lease.worker_id != worker_id:
                        raise HTTPException(
                            status_code=409,
                            detail="Agent run cannot be claimed in its current state.",
                        )

                if run.status not in ("pending", "waiting_approval", "interrupted", "paused", "running"):
                    raise HTTPException(
                        status_code=409,
                        detail="Agent run cannot be claimed in its current state.",
                    )

                expires = now + dt.timedelta(seconds=max(1, int(lease_seconds)))
                if lease is None:
                    lease = WeAIExecutionLease(
                        run_id=r_uuid,
                        worker_id=worker_id,
                        fencing_token=1,
                        heartbeat_at=now,
                        expires_at=expires,
                    )
                    db.add(lease)
                else:
                    lease.fencing_token = int(lease.fencing_token) + 1
                    lease.worker_id = worker_id
                    lease.heartbeat_at = now
                    lease.expires_at = expires
                    run.current_turn = int(run.current_turn) + 1

                run.status = "running"
                run.updated_at = now
                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1

                started_event = WeAIRunEvent(
                    id=uuid.uuid4(),
                    run_id=r_uuid,
                    sequence=seq,
                    event_type="run.started",
                    payload_json={
                        "run_id": str(r_uuid),
                        "worker_id": worker_id,
                        "fencing_token": int(lease.fencing_token),
                    },
                    created_at=now,
                )
                db.add(started_event)
                await db.commit()
                return run, lease

    async def heartbeat_lease(
        self,
        run_id: str | uuid.UUID,
        worker_id: str,
        fencing_token: int,
        *,
        lease_seconds: int = 60,
    ) -> WeAIExecutionLease:
        """Renews worker lease heartbeat if fencing_token and worker_id still match."""
        r_uuid = to_uuid(run_id, "run")
        async with self._session_factory() as db:
            run = await db.get(WeAIRun, r_uuid)
            if run is None:
                raise HTTPException(status_code=404, detail="Agent run not found.")
            lease = await self._verify_fencing(db, run, worker_id=worker_id, fencing_token=fencing_token)
            assert lease is not None
            now = utcnow()
            lease.heartbeat_at = now
            lease.expires_at = now + dt.timedelta(seconds=max(1, int(lease_seconds)))
            await db.commit()
            return lease

    async def recover_expired_runs(self, *, now: dt.datetime | None = None) -> int:
        """Recovers runs with expired worker leases; quarantines non-idempotent in-flight tools."""
        current_time = _ensure_aware(now) or utcnow()
        recovered_count = 0

        async with self._session_factory() as db:
            stmt = (
                select(WeAIRun, WeAIExecutionLease)
                .join(WeAIExecutionLease, WeAIRun.id == WeAIExecutionLease.run_id)
                .where(WeAIRun.status == "running", WeAIExecutionLease.expires_at <= current_time)
                .with_for_update()
            )
            rows = (await db.execute(stmt)).all()
            for run, lease in rows:
                inv_stmt = (
                    select(WeAIToolInvocation)
                    .where(WeAIToolInvocation.run_id == run.id, WeAIToolInvocation.status == "running")
                    .with_for_update()
                )
                running_invs = list((await db.scalars(inv_stmt)).all())
                has_unsafe = False
                for inv in running_invs:
                    retry_safe = bool(((inv.arguments_json or {}).get("_meta") or {}).get("retry_safe", False))
                    if retry_safe:
                        inv.status = "pending"
                    else:
                        has_unsafe = True
                        inv.status = "unknown"
                        inv.quarantined = True
                        inv.quarantine_reason = "Worker lease expired during non-idempotent external tool execution"

                seq = int(run.next_event_sequence)
                run.next_event_sequence = seq + 1
                if has_unsafe:
                    run.status = "paused"
                    run.error_json = {
                        "code": "EXTERNAL_OUTCOME_UNKNOWN",
                        "message": "Worker lease expired while external tool side effect was in flight.",
                    }
                    ev_type = "run.recovery_required"
                else:
                    run.status = "interrupted"
                    ev_type = "run.interrupted"

                run.updated_at = current_time
                db.add(
                    WeAIRunEvent(
                        id=uuid.uuid4(),
                        run_id=run.id,
                        sequence=seq,
                        event_type=ev_type,
                        payload_json={"run_id": str(run.id), "status": run.status},
                        created_at=current_time,
                    )
                )
                recovered_count += 1

            if recovered_count:
                await db.commit()
        return recovered_count
