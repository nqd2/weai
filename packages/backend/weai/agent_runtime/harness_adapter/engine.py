"""WeAIHarnessEngine composing App -> User -> Session -> Run over the weai_enterprise profile."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from harness.bootstrap import HarnessApp, build_default_registry
from harness.config.loader import resolve_4_layers
from harness.config.registry import ConfigRegistry, ConfigRegistryError
from harness.config.schema import PatchLayer, PluginEntry, ResolvedConfig
from harness.kernel.context import Context
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import (
    ChatMessage,
    EventPage,
    Principal,
    RunBinding,
    RunStatus,
    TurnEvent,
)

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
from .plugins.approval_plugin import WeAIApprovalConfig, WeAIApprovalPlugin
from .plugins.document_plugin import WeAIDocumentPlugin
from .plugins.google_workspace_plugin import WeAIGoogleWorkspacePlugin
from .plugins.guard_and_ui_plugins import WeAIA2UIPlugin, WeAIToolGuardPlugin
from .plugins.sandbox_plugin import WeAISandboxPlugin
from .provider_plugin import ProviderGatewayConfig, WeAIProviderGatewayPlugin
from .storage.plugin import WeAIPostgresStoragePlugin
from .transport_plugin import WEAI_TRANSPORT_SERVICE, TransportConfig, WeAISocketIOTransportPlugin

if TYPE_CHECKING:
    pass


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


class WeAIRuntimeAdapterPlugin:
    """Profile plugin for ``weai.runtime_adapter`` providing PostgreSQL storage and binding checks."""

    name: str = 'weai-runtime-adapter'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(
        self,
        repository: AgentRepository | None = None,
        *,
        artifact_store: AgentArtifactStore | None = None,
    ) -> None:
        self._repository = repository
        self._artifact_store = artifact_store

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAIPostgresStoragePlugin and enforce ConversationEngineBinding on turns."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        expected_type = str(cfg.get('engine_type', HARNESS_ENGINE_TYPE))
        expected_version = str(cfg.get('engine_version', HARNESS_ENGINE_VERSION))
        repo = cfg.get('repository') or self._repository
        art_store = cfg.get('artifact_store') or self._artifact_store

        await ctx.plugin(
            WeAIPostgresStoragePlugin(repo, artifact_store=art_store),
            {'repository': repo, 'artifact_store': art_store},
            entry_id='weai:postgres_storage',
        )

        async def _enforce_binding(payload: Mapping[str, Any]) -> None:
            binding = payload.get('binding')
            if binding is not None and (
                getattr(binding, 'engine_type', None) != expected_type
                or getattr(binding, 'engine_version', None) != expected_version
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        'code': 'runtime_binding_mismatch',
                        'message': (
                            f'Run binding {binding.engine_type}:{binding.engine_version} '
                            f'mismatches {expected_type}:{expected_version}'
                        ),
                    },
                )

        ctx.events.on('agent/turn-starting', _enforce_binding)


def _coerce_principal(user: Any, *, owner_id: str | None = None) -> Principal:
    if isinstance(user, Principal):
        return user
    if isinstance(user, Mapping):
        uid = str(user.get('id') or owner_id or '')
        roles = tuple(str(r) for r in (user.get('roles') or ([user['role']] if user.get('role') else ())))
        groups = tuple(str(g) for g in (user.get('group_ids') or ()))
        scopes = tuple(str(s) for s in (user.get('scopes') or ()))
        meta = {k: v for k, v in user.items() if k not in {'id', 'role', 'roles', 'group_ids', 'scopes'}}
        return Principal(
            user_id=uid,
            roles=roles,
            group_ids=groups,
            tenant_id=user.get('tenant_id'),
            scopes=scopes,
            is_internal=bool(user.get('is_internal', False)),
            metadata=meta,
        )
    if user is not None:
        uid = str(getattr(user, 'id', owner_id or ''))
        role = getattr(user, 'role', None)
        roles = (str(role),) if role else ()
        return Principal(user_id=uid, roles=roles)
    if not owner_id:
        raise ValueError('owner_id or authenticated user is required')
    return Principal(user_id=owner_id)


def _coerce_messages(messages: Sequence[Any] | None) -> tuple[ChatMessage, ...]:
    if not messages:
        return ()
    result: list[ChatMessage] = []
    for item in messages:
        if isinstance(item, ChatMessage):
            result.append(item)
        elif isinstance(item, Mapping):
            content = item.get('content', '')
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            result.append(
                ChatMessage(
                    role=str(item.get('role', 'user')),  # type: ignore[arg-type]
                    content=content,
                    name=item.get('name'),
                    metadata=dict(item.get('metadata') or {}),
                )
            )
    return tuple(result)


def _run_status_to_dict(status: RunStatus, *, idempotent_replay: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        'turn_id': status.run_id,
        'run_id': status.run_id,
        'session_id': status.session_id,
        'owner_id': status.owner_id,
        'status': status.status,
        'cancel_requested': status.cancel_requested,
        'latest_sequence': status.latest_sequence,
        'checkpoint_version': status.checkpoint_version,
        'error': status.error,
        'conversation_binding': {
            'engine_type': status.binding.engine_type,
            'engine_version': status.binding.engine_version,
        },
        'run_binding': asdict(status.binding),
    }
    if idempotent_replay:
        payload['idempotent_replay'] = True
    return payload


def _snapshot_to_dict(snapshot: Any) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    if isinstance(snapshot, RunStatus):
        return _run_status_to_dict(snapshot)
    if isinstance(snapshot, Mapping):
        return dict(snapshot)
    if hasattr(snapshot, 'version') and hasattr(snapshot, 'binding'):
        return {
            'run_id': snapshot.run_id,
            'session_id': snapshot.session_id,
            'version': snapshot.version,
            'sequence': snapshot.sequence,
            'binding': asdict(snapshot.binding),
            'state': dict(snapshot.state),
        }
    return None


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

        self.resolved_config: ResolvedConfig = self._build_resolved_config()
        self.registry: ConfigRegistry = self._build_registry()
        self.app: HarnessApp = HarnessApp(self.resolved_config, registry=self.registry)
        self._start_lock = asyncio.Lock()

    def _build_overlay_plugins(self) -> list[PluginEntry]:
        plugins: list[PluginEntry] = [
            PluginEntry(
                entry_id='runtime_adapter',
                plugin='weai.runtime_adapter',
                enabled=True,
                config={
                    'engine_type': self.engine_binding.engine_type,
                    'engine_version': self.engine_binding.engine_version,
                },
            ),
            PluginEntry(
                entry_id='agent_loop',
                plugin='harness.agent_loop',
                enabled=True,
                config={
                    'max_steps': self._max_steps,
                    'engine_type': self.engine_binding.engine_type,
                    'engine_version': self.engine_binding.engine_version,
                },
            ),
        ]
        if self._tool_guard_config:
            plugins.append(
                PluginEntry(
                    entry_id='tool_guard',
                    plugin='weai.tool_guard',
                    enabled=True,
                    config={'quarantine_unknown_outcomes': True, **self._tool_guard_config},
                )
            )
        if self._enable_sandbox:
            plugins.append(
                PluginEntry(
                    entry_id='sandbox',
                    plugin='weai.sandbox',
                    enabled=True,
                    config={'mode': self._sandbox_config.get('mode', 'read-only'), **self._sandbox_config},
                )
            )
        if self._enable_google_workspace:
            plugins.append(
                PluginEntry(
                    entry_id='google_workspace',
                    plugin='weai.google_workspace',
                    enabled=True,
                    config=self._google_workspace_config,
                )
            )
        plugins.append(
            PluginEntry(
                entry_id='a2ui',
                plugin='weai.a2ui',
                enabled=True,
                config={},
            )
        )
        return plugins

    def _build_resolved_config(self) -> ResolvedConfig:
        overlay_plugins = self._build_overlay_plugins()
        extra_overlay = self._runtime_overlay
        if isinstance(extra_overlay, PatchLayer):
            overlay_plugins.extend(extra_overlay.plugins)
            if extra_overlay.allow_code_plugins is True:
                raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
        elif isinstance(extra_overlay, Mapping):
            if extra_overlay.get('allow_code_plugins') is True:
                raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
            for item in extra_overlay.get('plugins', ()):
                overlay_plugins.append(item if isinstance(item, PluginEntry) else PluginEntry.model_validate(item))

        runtime_overlay = PatchLayer(
            layer='runtime_overlay',
            name='weai-harness-overlay',
            allow_code_plugins=False,
            plugins=overlay_plugins,
        )
        resolved = resolve_4_layers(
            profile='weai_enterprise',
            user_patch=self._user_patch,
            runtime_overlay=runtime_overlay,
        )
        if resolved.allow_code_plugins:
            raise ConfigRegistryError('WeAI enterprise profile forbids allow_code_plugins=true')
        return resolved

    def _build_registry(self) -> ConfigRegistry:
        provider_cfg = (
            self._provider_config
            if isinstance(self._provider_config, ProviderGatewayConfig)
            else ProviderGatewayConfig(**dict(self._provider_config or {}))
        )
        transport_cfg = (
            self._transport_config
            if isinstance(self._transport_config, TransportConfig)
            else TransportConfig(repository=self.repository, **dict(self._transport_config or {}))
        )
        approval_cfg = (
            self._approval_config
            if isinstance(self._approval_config, WeAIApprovalConfig)
            else WeAIApprovalConfig(repository=self.repository, **dict(self._approval_config or {}))
        )
        plugins: dict[str, Any] = {
            'weai.runtime_adapter': lambda: WeAIRuntimeAdapterPlugin(
                self.repository, artifact_store=self.artifact_store
            ),
            'weai.storage_postgres': lambda: WeAIPostgresStoragePlugin(
                self.repository, artifact_store=self.artifact_store
            ),
            'weai.event_sink': lambda: WeAISocketIOTransportPlugin(transport_cfg),
            'weai.provider_gateway': lambda: WeAIProviderGatewayPlugin(provider_cfg),
            'weai.tool_guard': lambda: WeAIToolGuardPlugin(),
            'weai.document_api': lambda: WeAIDocumentPlugin(handlers=self._document_handlers),
            'weai.approval_bridge': lambda: WeAIApprovalPlugin(approval_cfg),
            'weai.sandbox': lambda: WeAISandboxPlugin(),
            'weai.google_workspace': lambda: WeAIGoogleWorkspacePlugin(),
            'weai.a2ui': lambda: WeAIA2UIPlugin(),
            **self._extra_plugins,
        }
        return build_default_registry(extra_plugins=plugins)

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
        principal = _coerce_principal(user, owner_id=owner_id)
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
        start_req = request if request is not None else self._build_start_request(kwargs)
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
            return _run_status_to_dict(status)
        finally:
            await contexts.dispose()

    def _build_start_request(self, kwargs: Mapping[str, Any]) -> StartRunRequest:
        user = kwargs.get('user')
        user_id = getattr(user, 'id', '') or (user.get('id') if isinstance(user, Mapping) else '')
        owner_id = str(kwargs.get('owner_id') or user_id)
        if not owner_id:
            raise ValueError('owner_id is required to start a harness run')
        chat_id = kwargs.get('chat_id')
        session_id = str(kwargs.get('session_id') or chat_id or uuid.uuid4())
        run_id = str(kwargs.get('run_id') or kwargs.get('turn_id') or uuid.uuid4())
        request_payload = kwargs.get('request_payload') if isinstance(kwargs.get('request_payload'), Mapping) else {}
        raw_messages = kwargs.get('messages') or request_payload.get('messages') or ()
        messages = _coerce_messages(raw_messages)
        meta = dict(kwargs.get('metadata') or {})
        if chat_id and 'chat_id' not in meta:
            meta['chat_id'] = chat_id
        if kwargs.get('chat_message_id') and 'message_id' not in meta:
            meta['message_id'] = kwargs['chat_message_id']
        idem = str(
            kwargs.get('idempotency_key')
            or _default_idempotency_key(
                session_id=session_id,
                chat_message_id=kwargs.get('chat_message_id'),
                user_message_id=kwargs.get('user_message_id'),
                run_id=run_id,
            )
        )
        binding = RunBinding(
            engine_type=self.engine_binding.engine_type,
            engine_version=self.engine_binding.engine_version,
            engine_run_id=run_id,
            engine_thread_id=session_id,
            tool_contract_version=str(kwargs.get('tool_contract_version', 'auto')),
            skill_snapshot_version=str(kwargs.get('skill_snapshot_version', 'auto')),
        )
        return StartRunRequest(
            run_id=run_id,
            session_id=session_id,
            owner_id=owner_id,
            messages=messages,
            idempotency_key=idem,
            binding=binding,
            model=kwargs.get('model_id') or kwargs.get('model') or request_payload.get('model'),
            metadata=meta,
        )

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
            'snapshot': _snapshot_to_dict(page.snapshot),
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
        return _run_status_to_dict(status)

    async def cancel(self, turn_id: str, *, owner_id: str, reason: str = '') -> dict[str, Any]:
        """Idempotently request run cancellation without masking quarantined side effects."""
        await self.ensure_started()
        status = await self._agent_loop().cancel(turn_id, owner_id=owner_id, reason=reason)
        transport = self.app.ctx.try_get(WEAI_TRANSPORT_SERVICE)
        if transport is not None:
            await transport.flush()
        return _run_status_to_dict(status)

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
        return _run_status_to_dict(status)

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
                return _run_status_to_dict(status)
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f'Run {turn_id!r} did not settle within {timeout_s}s (status={status.status})')
            await asyncio.sleep(0.02)


def _default_idempotency_key(
    *,
    session_id: str,
    chat_message_id: Any,
    user_message_id: Any,
    run_id: str,
) -> str:
    stable = chat_message_id or user_message_id
    if stable:
        raw = f'harness:{session_id}:{stable}'
        return raw if len(raw) <= 255 else f'harness:sha256:{hashlib.sha256(raw.encode("utf-8")).hexdigest()}'
    return f'harness:{run_id}'
