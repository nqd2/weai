"""WeAIHarnessEngine composing App -> User -> Session -> Run over the weai_enterprise profile."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from harness.bootstrap import HarnessApp
from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, ResolvedConfig
from harness.kernel.context import Context
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import EventPage, RunBinding, TurnEvent

from ..artifacts import AgentArtifactStore
from ..contracts import (
    HARNESS_ENGINE_TYPE,
    HARNESS_ENGINE_VERSION,
    resolve_engine_binding,
    validate_checkpoint_binding,
)
from ..contracts import (
    ConversationEngineBinding as ContractConversationEngineBinding,
)
from ..repository import AgentRepository
from .config_builder import build_harness_registry, build_resolved_config
from .dto_coercion import (
    build_start_request,
    coerce_principal,
    run_status_to_dict,
    snapshot_to_dict,
)
from .plugins.approval_plugin import WeAIApprovalConfig
from .provider_plugin import ProviderGatewayConfig
from .transport_plugin import WEAI_TRANSPORT_SERVICE, TransportConfig


@dataclass(frozen=True, slots=True)
class ComposedRunContexts:
    """Four-level Cordis context hierarchy (App -> User -> Session -> Run)."""

    app: Context
    user: Context
    session: Context
    run: Context

    async def dispose(self) -> None:
        """Dispose Run, Session, and User child scopes in reverse order."""
        await self.run.dispose()
        await self.session.dispose()
        await self.user.dispose()


class WeAIHarnessEngine:
    """Opt-in WeAI agent engine mounted onto packages/harness with the weai_enterprise profile."""

    def __init__(
        self,
        *,
        repository: AgentRepository | None = None,
        artifact_store: AgentArtifactStore | None = None,
        engine_version: str = HARNESS_ENGINE_VERSION,
        provider_config: ProviderGatewayConfig | Mapping[str, Any] | None = None,
        transport_config: TransportConfig | Mapping[str, Any] | None = None,
        approval_config: WeAIApprovalConfig | Mapping[str, Any] | None = None,
        tool_guard_config: Mapping[str, Any] | None = None,
        sandbox_config: Mapping[str, Any] | None = None,
        google_workspace_config: Mapping[str, Any] | None = None,
        document_handlers: Mapping[str, Any] | None = None,
        enable_sandbox: bool = False,
        enable_google_workspace: bool = False,
        user_patch: PatchLayer | Mapping[str, Any] | None = None,
        runtime_overlay: PatchLayer | Mapping[str, Any] | None = None,
        extra_plugins: Mapping[str, Any] | None = None,
        max_steps: int = 40,
    ) -> None:
        self.repository = repository
        self.artifact_store = artifact_store
        self.engine_binding = ContractConversationEngineBinding(HARNESS_ENGINE_TYPE, engine_version)
        self._provider_config = provider_config
        self._transport_config = transport_config
        self._approval_config = approval_config
        self._tool_guard_config = dict(tool_guard_config or {})
        self._sandbox_config = dict(sandbox_config or {})
        self._google_workspace_config = dict(google_workspace_config or {})
        self._document_handlers = dict(document_handlers or {})
        self._enable_sandbox = enable_sandbox
        self._enable_google_workspace = enable_google_workspace
        self._user_patch = user_patch
        self._runtime_overlay = runtime_overlay
        self._extra_plugins = dict(extra_plugins or {})
        self._max_steps = max_steps

        self.resolved_config: ResolvedConfig = build_resolved_config(
            engine_type=self.engine_binding.engine_type,
            engine_version=self.engine_binding.engine_version,
            max_steps=self._max_steps,
            tool_guard_config=self._tool_guard_config,
            sandbox_config=self._sandbox_config,
            google_workspace_config=self._google_workspace_config,
            enable_sandbox=self._enable_sandbox,
            enable_google_workspace=self._enable_google_workspace,
            user_patch=self._user_patch,
            runtime_overlay=self._runtime_overlay,
        )
        self.registry: ConfigRegistry = build_harness_registry(
            repository=self.repository,
            artifact_store=self.artifact_store,
            provider_config=self._provider_config,
            transport_config=self._transport_config,
            approval_config=self._approval_config,
            document_handlers=self._document_handlers,
            extra_plugins=self._extra_plugins,
        )
        self.app: HarnessApp = HarnessApp(self.resolved_config, registry=self.registry)
        self._start_lock = asyncio.Lock()

    async def ensure_started(self) -> Context:
        """Start HarnessApp and mount all validated weai_enterprise plugins once."""
        if self.app._started:
            return self.app.ctx
        async with self._start_lock:
            return await self.app.start()

    async def close(self) -> None:
        """Dispose HarnessApp and all mounted plugin scopes."""
        await self.app.close()

    async def __aenter__(self) -> WeAIHarnessEngine:
        await self.ensure_started()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def compose_contexts(
        self,
        *,
        user: Any = None,
        owner_id: str | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        run_binding: RunBinding | None = None,
        workspace: Any = None,
    ) -> ComposedRunContexts:
        """Compose AppContext -> UserContext -> SessionContext -> RunContext hierarchy."""
        app_ctx = await self.ensure_started()
        principal = coerce_principal(user, owner_id=owner_id)
        eff_session_id = session_id or str(uuid.uuid4())
        eff_run_id = run_id or str(uuid.uuid4())
        user_ctx = app_ctx.fork_user(principal)
        session_ctx = user_ctx.fork_session(eff_session_id, workspace=workspace)
        run_ctx = session_ctx.fork_run(eff_run_id, binding=run_binding)
        return ComposedRunContexts(app=app_ctx, user=user_ctx, session=session_ctx, run=run_ctx)

    def _storage(self) -> StorageService:
        return self.app.ctx.get(STORAGE_SERVICE)

    def _agent_loop(self) -> AgentLoopService:
        return self.app.ctx.get(AGENT_LOOP_SERVICE)

    async def _check_existing_conversation_binding(
        self, *, owner_id: str, chat_id: str | None, session_id: str | None
    ) -> None:
        if self.repository is None:
            return
        existing = None
        if session_id:
            existing = await self.repository.get_session(session_id, owner_id=owner_id)
        if existing is None and chat_id:
            existing = await self.repository.get_session_for_chat(chat_id, owner_id=owner_id)
        if existing is not None:
            resolve_engine_binding(
                session=existing,
                engine_type=self.engine_binding.engine_type,
                engine_version=self.engine_binding.engine_version,
                strict_existing=True,
            )

    async def start(
        self,
        request: StartRunRequest | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Start or idempotently return a run on the weai.harness engine."""
        await self.ensure_started()
        start_req = (
            request
            if request is not None
            else build_start_request(
                kwargs,
                engine_type=self.engine_binding.engine_type,
                engine_version=self.engine_binding.engine_version,
            )
        )
        chat_id = start_req.metadata.get('chat_id')
        await self._check_existing_conversation_binding(
            owner_id=start_req.owner_id,
            chat_id=str(chat_id) if chat_id else None,
            session_id=start_req.session_id,
        )

        contexts = await self.compose_contexts(
            user=kwargs.get('user'),
            owner_id=start_req.owner_id,
            session_id=start_req.session_id,
            run_id=start_req.run_id,
            run_binding=start_req.binding,
            workspace=kwargs.get('workspace'),
        )
        try:
            transport = self.app.ctx.try_get(WEAI_TRANSPORT_SERVICE)
            if transport is not None:
                transport.bind_run(
                    start_req.run_id,
                    {
                        'chat_id': chat_id or start_req.session_id,
                        'message_id': start_req.metadata.get('message_id') or start_req.run_id,
                        'user_id': start_req.owner_id,
                        'session_id': start_req.session_id,
                    },
                )
            status = await self._agent_loop().start(start_req)
            return run_status_to_dict(status)
        finally:
            await contexts.dispose()

    async def stream(
        self,
        turn_id: str,
        *,
        owner_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Replay durable events strictly after after_sequence with gap and snapshot cues."""
        await self.ensure_started()
        page = await self._storage().list_events(
            turn_id, after_sequence=after_sequence, limit=limit, owner_id=owner_id
        )
        status = await self._storage().get_run_status(turn_id, owner_id=owner_id)
        latest_sequence = status.latest_sequence if status is not None else page.next_after_sequence
        return {
            'turn_id': turn_id,
            'events': list(page.events),
            'first_available_sequence': page.events[0].sequence if page.events else None,
            'latest_sequence': latest_sequence,
            'next_after_sequence': page.next_after_sequence,
            'has_more': page.next_after_sequence < latest_sequence,
            'gap_detected': page.gap_detected,
            'snapshot_required': page.snapshot_required,
            'snapshot': snapshot_to_dict(page.snapshot),
        }

    async def stream_live(
        self,
        turn_id: str,
        *,
        owner_id: str,
        after_sequence: int = 0,
        limit: int = 200,
    ) -> AsyncIterator[TurnEvent | EventPage]:
        """Stream live TurnEvents or EventPage gap cues from AgentLoopService."""
        await self.ensure_started()
        async for item in self._agent_loop().stream(
            turn_id, owner_id=owner_id, after_sequence=after_sequence, limit=limit
        ):
            yield item

    async def get_status(self, turn_id: str, *, owner_id: str) -> dict[str, Any]:
        """Return owner-scoped status, binding, checkpoint version, and latest sequence."""
        await self.ensure_started()
        status = await self._storage().get_run_status(turn_id, owner_id=owner_id)
        if status is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        return run_status_to_dict(status)

    async def cancel(self, turn_id: str, *, owner_id: str, reason: str = '') -> dict[str, Any]:
        """Idempotently request run cancellation without masking quarantined side effects."""
        await self.ensure_started()
        status = await self._agent_loop().cancel(turn_id, owner_id=owner_id, reason=reason)
        transport = self.app.ctx.try_get(WEAI_TRANSPORT_SERVICE)
        if transport is not None:
            await transport.flush()
        return run_status_to_dict(status)

    async def resume(
        self,
        turn_id: str,
        *,
        owner_id: str,
        resolution: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resume a paused run; rejects cross-engine checkpoints and quarantined outcomes."""
        await self.ensure_started()
        if self.repository is not None:
            turn = await self.repository.get_owned_turn(turn_id, owner_id=owner_id)
            if turn is None:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            session = await self.repository.get_turn_session(turn.session_id)
            if session is None or ContractConversationEngineBinding.from_session(session) != self.engine_binding:
                raise HTTPException(
                    status_code=409,
                    detail={
                        'code': 'runtime_binding_mismatch',
                        'message': 'Run is bound to another execution engine.',
                    },
                )
            cp = await self.repository.latest_checkpoint(turn_id)
            if cp is not None:
                validate_checkpoint_binding(cp, self.engine_binding)
            if await self.repository.has_unknown_tool_outcomes(turn_id):
                raise HTTPException(
                    status_code=409,
                    detail={
                        'code': 'tool_outcome_unknown',
                        'message': 'An unknown external tool outcome blocks resume.',
                    },
                )
        status = await self._agent_loop().resume(turn_id, owner_id=owner_id, resolution=resolution)
        return run_status_to_dict(status)

    async def wait_for_run(self, turn_id: str, *, owner_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
        """Await completion or pause of an active run and flush transport events."""
        await self.ensure_started()
        deadline = asyncio.get_running_loop().time() + timeout_s
        terminal = {'completed', 'failed', 'cancelled', 'waiting_approval', 'waiting_user_input', 'quarantined'}
        while True:
            status = await self._storage().get_run_status(turn_id, owner_id=owner_id)
            if status is None:
                raise HTTPException(status_code=404, detail='Agent turn not found.')
            if status.status in terminal:
                transport = self.app.ctx.try_get(WEAI_TRANSPORT_SERVICE)
                if transport is not None:
                    await transport.flush()
                return run_status_to_dict(status)
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f'Run {turn_id!r} did not settle within {timeout_s}s (status={status.status})')
            await asyncio.sleep(0.02)
