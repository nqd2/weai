"""MCP gateway plugin implementing one-ForkScope-per-server lifecycle over mcp==2.3.0."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field

from harness.kernel.scope import ForkScope
from harness.seams.mcp import MCP_SERVICE, McpServerConfig, McpService, McpToolSpec, McpTransport
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService
from harness.seams.types import ToolResultBlock

if TYPE_CHECKING:
    from harness.kernel.context import Context

McpTransportFactory = Callable[
    [McpServerConfig, Mapping[str, str]],
    AbstractAsyncContextManager[Any],
]
CredentialProvider = Callable[[str, str], Awaitable[Mapping[str, str]] | Mapping[str, str]]

_DEFAULT_TIMEOUT_S = 30.0
_DEFAULT_RATE_LIMIT_CALLS = 60
_DEFAULT_RATE_LIMIT_WINDOW_S = 60.0


class McpBridgeError(RuntimeError):
    """Base error raised by McpBridgePlugin."""


class McpServerNotFoundError(McpBridgeError, KeyError):
    """Raised when referencing an unmounted or unknown MCP server."""


class McpAccessError(McpBridgeError, PermissionError):
    """Raised when an owner is not authorized to access an MCP server."""


class McpRateLimitError(McpBridgeError):
    """Raised when an MCP server exceeds its configured per-server rate limit."""


class McpServerConfigSchema(BaseModel):
    """Strict Pydantic schema for declarative MCP server entries."""

    model_config = ConfigDict(extra='forbid')

    server_id: str = Field(min_length=1, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
    name: str = Field(min_length=1)
    transport: McpTransport
    endpoint_or_command: str = Field(min_length=1)
    args: tuple[str, ...] = ()
    requires_confirmation: bool = True
    timeout_s: float = Field(default=_DEFAULT_TIMEOUT_S, gt=0.0, le=600.0)
    rate_limit_calls: int = Field(default=_DEFAULT_RATE_LIMIT_CALLS, ge=0)
    rate_limit_window_s: float = Field(default=_DEFAULT_RATE_LIMIT_WINDOW_S, gt=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_dataclass(self) -> McpServerConfig:
        """Convert validated schema into canonical McpServerConfig."""
        meta = dict(self.metadata)
        meta.setdefault('timeout_s', self.timeout_s)
        meta.setdefault('rate_limit_calls', self.rate_limit_calls)
        meta.setdefault('rate_limit_window_s', self.rate_limit_window_s)
        return McpServerConfig(
            server_id=self.server_id,
            name=self.name,
            transport=self.transport,
            endpoint_or_command=self.endpoint_or_command,
            args=self.args,
            requires_confirmation=self.requires_confirmation,
            metadata=meta,
        )


@dataclass(frozen=True, slots=True)
class McpBridgeConfig:
    """Configuration for McpBridgePlugin."""

    servers: tuple[McpServerConfig, ...] = ()
    default_timeout_s: float = _DEFAULT_TIMEOUT_S
    default_rate_limit_calls: int = _DEFAULT_RATE_LIMIT_CALLS
    default_rate_limit_window_s: float = _DEFAULT_RATE_LIMIT_WINDOW_S
    credentials: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    credential_provider: CredentialProvider | None = None
    transport_factory: McpTransportFactory | None = None
    transport_factories: Mapping[str, McpTransportFactory] = field(default_factory=dict)


def _coerce_server(raw: Any) -> McpServerConfig:
    if isinstance(raw, McpServerConfig):
        return raw
    if isinstance(raw, McpServerConfigSchema):
        return raw.to_dataclass()
    if isinstance(raw, Mapping):
        return McpServerConfigSchema.model_validate(dict(raw)).to_dataclass()
    raise TypeError(f'Unsupported MCP server config: {type(raw).__name__}')


def _resolve_config(config: Any) -> McpBridgeConfig:
    if config is None:
        return McpBridgeConfig()
    if isinstance(config, McpBridgeConfig):
        return config
    if isinstance(config, Mapping):
        raw_servers = config.get('servers', ())
        servers = tuple(_coerce_server(item) for item in raw_servers)
        return McpBridgeConfig(
            servers=servers,
            default_timeout_s=float(config.get('default_timeout_s', _DEFAULT_TIMEOUT_S)),
            default_rate_limit_calls=int(config.get('default_rate_limit_calls', _DEFAULT_RATE_LIMIT_CALLS)),
            default_rate_limit_window_s=float(config.get('default_rate_limit_window_s', _DEFAULT_RATE_LIMIT_WINDOW_S)),
            credentials=dict(config.get('credentials') or {}),
            credential_provider=config.get('credential_provider'),
            transport_factory=config.get('transport_factory'),
            transport_factories=dict(config.get('transport_factories') or {}),
        )
    raise TypeError(f'Unsupported McpBridgePlugin config: {type(config).__name__}')


class _SlidingWindowLimiter:
    """Per-server sliding-window rate limiter using monotonic timestamps."""

    def __init__(self, max_calls: int, window_s: float) -> None:
        self._max_calls = max_calls
        self._window_s = window_s
        self._timestamps: deque[float] = deque()

    def acquire(self, server_id: str) -> None:
        if self._max_calls <= 0:
            return
        now = time.monotonic()
        cutoff = now - self._window_s
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self._max_calls:
            raise McpRateLimitError(
                f'MCP server {server_id!r} rate limit exceeded ({self._max_calls} calls/{self._window_s}s)'
            )
        self._timestamps.append(now)


def _allowed_owners(cfg: McpServerConfig) -> tuple[str, ...]:
    owners: list[str] = []
    single = cfg.metadata.get('owner_id')
    if isinstance(single, str) and single.strip():
        owners.append(single.strip())
    many = cfg.metadata.get('allowed_owners')
    if isinstance(many, Sequence) and not isinstance(many, (str, bytes)):
        owners.extend(str(item).strip() for item in many if str(item).strip())
    return tuple(dict.fromkeys(owners))


def _check_owner_access(cfg: McpServerConfig, owner_id: str) -> bool:
    owners = _allowed_owners(cfg)
    if not owners:
        return True
    return owner_id in owners


def _server_timeout(cfg: McpServerConfig, bridge_cfg: McpBridgeConfig) -> float:
    raw = cfg.metadata.get('timeout_s', bridge_cfg.default_timeout_s)
    return max(0.05, float(raw))


def _server_rate_limit(cfg: McpServerConfig, bridge_cfg: McpBridgeConfig) -> tuple[int, float]:
    calls = int(cfg.metadata.get('rate_limit_calls', bridge_cfg.default_rate_limit_calls))
    window_s = float(cfg.metadata.get('rate_limit_window_s', bridge_cfg.default_rate_limit_window_s))
    return calls, max(0.05, window_s)


def _build_stdio_env(cfg: McpServerConfig, creds: Mapping[str, str]) -> dict[str, str] | None:
    base_env = cfg.metadata.get('env')
    merged: dict[str, str] = {}
    if isinstance(base_env, Mapping):
        merged.update({str(k): str(v) for k, v in base_env.items()})
    env_map = cfg.metadata.get('credential_env_map')
    if isinstance(env_map, Mapping):
        for cred_key, env_name in env_map.items():
            if cred_key in creds:
                merged[str(env_name)] = str(creds[cred_key])
    else:
        for cred_key, cred_val in creds.items():
            merged[str(cred_key)] = str(cred_val)
    return merged or None


def _apply_default_auth_header(headers: dict[str, str], creds: Mapping[str, str]) -> None:
    if 'authorization' in creds:
        headers['Authorization'] = str(creds['authorization'])
    elif 'Authorization' in creds:
        headers['Authorization'] = str(creds['Authorization'])
    elif 'bearer_token' in creds:
        headers['Authorization'] = f'Bearer {creds["bearer_token"]}'
    elif 'token' in creds:
        headers['Authorization'] = f'Bearer {creds["token"]}'
    for key, val in creds.items():
        if key not in ('authorization', 'Authorization', 'bearer_token', 'token'):
            headers[str(key)] = str(val)


def _build_http_headers(cfg: McpServerConfig, creds: Mapping[str, str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    base_headers = cfg.metadata.get('headers')
    if isinstance(base_headers, Mapping):
        headers.update({str(k): str(v) for k, v in base_headers.items()})
    header_map = cfg.metadata.get('credential_header_map')
    if isinstance(header_map, Mapping):
        for cred_key, header_name in header_map.items():
            if cred_key in creds:
                headers[str(header_name)] = str(creds[cred_key])
        return headers
    _apply_default_auth_header(headers, creds)
    return headers


def _convert_mcp_tool(cfg: McpServerConfig, tool: Any) -> tuple[McpToolSpec, ToolDefinition]:
    tool_name = str(getattr(tool, 'name'))
    namespaced = f'mcp__{cfg.server_id}__{tool_name}'
    description = str(getattr(tool, 'description', None) or f'MCP tool {tool_name} from {cfg.server_id}')
    raw_schema = getattr(tool, 'input_schema', None)
    if raw_schema is None:
        raw_schema = getattr(tool, 'inputSchema', None)
    input_schema = dict(raw_schema) if isinstance(raw_schema, Mapping) else {'type': 'object', 'properties': {}}

    annotations = getattr(tool, 'annotations', None)
    read_only = bool(getattr(annotations, 'read_only_hint', getattr(annotations, 'readOnlyHint', False)))
    idempotent = bool(getattr(annotations, 'idempotent_hint', getattr(annotations, 'idempotentHint', False)))
    requires_approval = cfg.requires_confirmation and not (read_only and cfg.metadata.get('auto_allow_readonly'))

    spec = McpToolSpec(
        server_id=cfg.server_id,
        tool_name=tool_name,
        namespaced_name=namespaced,
        description=description,
        input_schema=input_schema,
        requires_confirmation=requires_approval,
    )
    definition = ToolDefinition(
        name=namespaced,
        description=description,
        parameters_schema=input_schema,
        read_only=read_only,
        idempotent=idempotent,
        requires_approval=requires_approval,
    )
    return spec, definition


def _extract_call_result_text(result: Any) -> tuple[str, bool]:
    is_error = bool(getattr(result, 'is_error', getattr(result, 'isError', False)))
    structured = getattr(result, 'structured_content', getattr(result, 'structuredContent', None))
    content_items = getattr(result, 'content', None) or ()
    parts: list[str] = []
    for item in content_items:
        text = getattr(item, 'text', None)
        if text is not None:
            parts.append(str(text))
        else:
            parts.append(str(item))
    if not parts and structured is not None:
        parts.append(str(structured))
    return '\n'.join(parts), is_error


@dataclass(slots=True)
class _MountedServerState:
    config: McpServerConfig
    fork_scope: ForkScope
    session: Any
    specs: tuple[McpToolSpec, ...]
    definitions: tuple[ToolDefinition, ...]
    limiter: _SlidingWindowLimiter
    timeout_s: float
    credentials: dict[str, str]


class _McpServerPlugin:
    """Internal per-server plugin mounted onto its own dedicated ForkScope."""

    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    def __init__(self, bridge: McpBridgeService, server_id: str) -> None:
        self.name = f'mcp-server:{server_id}'
        self._bridge = bridge

    async def apply(self, ctx: Context, config: Any) -> None:
        server_cfg = _coerce_server(config)
        creds = await self._bridge._resolve_credentials(server_cfg, owner_id=server_cfg.metadata.get('owner_id'))
        timeout_s = _server_timeout(server_cfg, self._bridge._config)

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        ready_fut: asyncio.Future[tuple[Any, Any]] = loop.create_future()
        task = asyncio.create_task(
            self._run_session_owner(server_cfg, creds, timeout_s, stop_event, ready_fut),
            name=f'mcp-server:{server_cfg.server_id}',
        )

        async def _close_owner() -> None:
            stop_event.set()
            await task

        ctx.scope.effect(_close_owner)

        try:
            session, list_res = await ready_fut
        except Exception:
            stop_event.set()
            if not task.done():
                await asyncio.gather(task, return_exceptions=True)
            raise

        raw_tools = getattr(list_res, 'tools', ()) or ()
        converted = [_convert_mcp_tool(server_cfg, t) for t in raw_tools]
        specs = tuple(pair[0] for pair in converted)
        definitions = tuple(pair[1] for pair in converted)

        calls, window_s = _server_rate_limit(server_cfg, self._bridge._config)
        state = _MountedServerState(
            config=server_cfg,
            fork_scope=ctx.scope.parent if isinstance(ctx.scope.parent, ForkScope) else ctx.scope,  # type: ignore[arg-type]
            session=session,
            specs=specs,
            definitions=definitions,
            limiter=_SlidingWindowLimiter(calls, window_s),
            timeout_s=timeout_s,
            credentials=creds,
        )
        self._bridge._register_state(server_cfg.server_id, state)
        ctx.scope.effect(lambda: self._bridge._unregister_state(server_cfg.server_id, state))

        ctx.inject([TOOL_SERVICE], lambda inj_ctx: self._register_tools(inj_ctx, state))

    async def _run_session_owner(
        self,
        cfg: McpServerConfig,
        creds: Mapping[str, str],
        timeout_s: float,
        stop_event: asyncio.Event,
        ready_fut: asyncio.Future[tuple[Any, Any]],
    ) -> None:
        """Own transport + ClientSession anyio cancel scopes inside one dedicated task."""
        async with AsyncExitStack() as stack:
            try:
                session = await self._open_session(stack, cfg, creds, timeout_s)
                list_res = await asyncio.wait_for(session.list_tools(), timeout=timeout_s)
            except BaseException as exc:
                if not ready_fut.done():
                    ready_fut.set_exception(exc)
                return
            if not ready_fut.done():
                ready_fut.set_result((session, list_res))
            await stop_event.wait()

    async def _open_session(
        self,
        stack: AsyncExitStack,
        cfg: McpServerConfig,
        creds: Mapping[str, str],
        timeout_s: float,
    ) -> Any:
        transport_cm = await self._bridge._build_transport(stack, cfg, creds, timeout_s)
        opened = await asyncio.wait_for(stack.enter_async_context(transport_cm), timeout=timeout_s)

        if hasattr(opened, 'list_tools') and hasattr(opened, 'call_tool'):
            if hasattr(opened, 'initialize'):
                await asyncio.wait_for(opened.initialize(), timeout=timeout_s)
            return opened

        if not isinstance(opened, tuple) or len(opened) < 2:
            raise McpBridgeError(f'Transport for {cfg.server_id!r} must yield (read_stream, write_stream)')
        read_stream, write_stream = opened[0], opened[1]
        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await asyncio.wait_for(session.initialize(), timeout=timeout_s)
        return session

    def _register_tools(self, inj_ctx: Context, state: _MountedServerState) -> None:
        tool_service: ToolService = inj_ctx.get(TOOL_SERVICE)
        for spec, definition in zip(state.specs, state.definitions, strict=True):
            disposer = tool_service.register(
                definition,
                self._make_handler(spec),
            )
            inj_ctx.scope.effect(disposer)

    def _make_handler(self, spec: McpToolSpec) -> Callable[[Mapping[str, Any], ToolExecutionContext], Awaitable[Any]]:
        async def _invoke_mcp(arguments: Mapping[str, Any], tool_ctx: ToolExecutionContext) -> ToolResultBlock:
            raw_result = await self._bridge.invoke(
                spec.server_id,
                spec.tool_name,
                arguments,
                owner_id=tool_ctx.principal.user_id,
                run_id=tool_ctx.run_id,
            )
            if isinstance(raw_result, ToolResultBlock):
                return ToolResultBlock(
                    call_id=tool_ctx.call_id,
                    name=spec.namespaced_name,
                    content=raw_result.content,
                    is_error=raw_result.is_error,
                )
            text, is_error = _extract_call_result_text(raw_result)
            return ToolResultBlock(
                call_id=tool_ctx.call_id,
                name=spec.namespaced_name,
                content=text,
                is_error=is_error,
            )

        return _invoke_mcp


class McpBridgeService:
    """Credential-isolated MCP discovery and invocation gateway managing one ForkScope per server."""

    def __init__(self, *, ctx: Context, config: McpBridgeConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._servers: dict[str, _MountedServerState] = {}
        self._forks: dict[str, ForkScope] = {}

    def _register_state(self, server_id: str, state: _MountedServerState) -> None:
        self._servers[server_id] = state

    def _unregister_state(self, server_id: str, state: _MountedServerState) -> None:
        if self._servers.get(server_id) is state:
            self._servers.pop(server_id, None)

    async def _resolve_credentials(
        self,
        cfg: McpServerConfig,
        *,
        owner_id: str | None = None,
    ) -> dict[str, str]:
        merged: dict[str, str] = {}
        if cfg.server_id in self._config.credentials:
            merged.update({str(k): str(v) for k, v in self._config.credentials[cfg.server_id].items()})
        if owner_id:
            scoped_key = f'{owner_id}:{cfg.server_id}'
            if scoped_key in self._config.credentials:
                merged.update({str(k): str(v) for k, v in self._config.credentials[scoped_key].items()})
        if self._config.credential_provider is not None:
            provided = self._config.credential_provider(owner_id or '', cfg.server_id)
            if hasattr(provided, '__await__'):
                provided = await provided
            if isinstance(provided, Mapping):
                merged.update({str(k): str(v) for k, v in provided.items()})
        return merged

    async def _build_transport(
        self,
        stack: AsyncExitStack,
        cfg: McpServerConfig,
        creds: Mapping[str, str],
        timeout_s: float,
    ) -> AbstractAsyncContextManager[Any]:
        custom_factory = self._config.transport_factories.get(cfg.server_id) or self._config.transport_factory
        if custom_factory is not None:
            return custom_factory(cfg, creds)

        if cfg.transport == 'stdio':
            env = _build_stdio_env(cfg, creds)
            cwd = cfg.metadata.get('cwd')
            params = StdioServerParameters(
                command=cfg.endpoint_or_command,
                args=list(cfg.args),
                env=env,
                cwd=str(cwd) if cwd is not None else None,
            )
            return stdio_client(params)

        headers = _build_http_headers(cfg, creds)
        if cfg.transport == 'streamable_http':
            http_client = await stack.enter_async_context(httpx.AsyncClient(headers=headers, timeout=timeout_s))
            return streamable_http_client(cfg.endpoint_or_command, http_client=http_client)

        if cfg.transport == 'sse':
            return sse_client(cfg.endpoint_or_command, headers=headers or None, timeout=timeout_s)

        raise ValueError(f'Unsupported MCP transport: {cfg.transport!r}')

    async def mount_server(self, server_config: McpServerConfig | Mapping[str, Any]) -> ForkScope:
        """Mount one MCP server into its own isolated ForkScope."""
        cfg = _coerce_server(server_config)
        if cfg.server_id in self._forks:
            await self.unmount_server(cfg.server_id)
        fork_scope = await self._ctx.plugin(
            _McpServerPlugin(self, cfg.server_id),
            cfg,
            entry_id=f'mcp:{cfg.server_id}',
        )
        self._forks[cfg.server_id] = fork_scope
        fork_scope.effect(lambda sid=cfg.server_id, fs=fork_scope: self._drop_fork(sid, fs))
        return fork_scope

    def _drop_fork(self, server_id: str, fork_scope: ForkScope) -> None:
        if self._forks.get(server_id) is fork_scope:
            self._forks.pop(server_id, None)

    async def unmount_server(self, server_id: str) -> bool:
        """Unmount a server ForkScope, removing registered tools and closing its client session."""
        fork_scope = self._forks.pop(server_id, None)
        if fork_scope is None:
            return False
        await fork_scope.dispose()
        return True

    async def reload_server(
        self,
        server_id: str,
        new_config: McpServerConfig | Mapping[str, Any] | None = None,
    ) -> ForkScope:
        """Reload a server ForkScope in-place with automatic rollback if reconnect fails."""
        fork_scope = self._forks.get(server_id)
        if fork_scope is None:
            if new_config is None:
                raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
            return await self.mount_server(new_config)
        target_cfg = _coerce_server(new_config) if new_config is not None else fork_scope.config
        await fork_scope.update(target_cfg)
        return fork_scope

    async def list_servers(self, *, owner_id: str) -> tuple[McpServerConfig, ...]:
        """List configured MCP servers accessible to ``owner_id``."""
        return tuple(
            self._servers[sid].config
            for sid in sorted(self._servers)
            if _check_owner_access(self._servers[sid].config, owner_id)
        )

    async def list_tools(
        self,
        server_id: str | None = None,
        *,
        owner_id: str,
    ) -> tuple[McpToolSpec, ...]:
        """Discover tools from one or all accessible MCP servers."""
        if server_id is not None:
            state = self._servers.get(server_id)
            if state is None:
                raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
            if not _check_owner_access(state.config, owner_id):
                raise McpAccessError(f'Owner {owner_id!r} cannot access MCP server {server_id!r}')
            return state.specs

        all_specs: list[McpToolSpec] = []
        for sid in sorted(self._servers):
            state = self._servers[sid]
            if _check_owner_access(state.config, owner_id):
                all_specs.extend(state.specs)
        return tuple(all_specs)

    async def invoke(
        self,
        server_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        owner_id: str,
        run_id: str,
    ) -> Any:
        """Invoke an MCP tool with per-owner isolation, rate limiting, timeout, and audit events."""
        state = self._servers.get(server_id)
        if state is None:
            raise McpServerNotFoundError(f'MCP server {server_id!r} is not mounted')
        if not _check_owner_access(state.config, owner_id):
            raise McpAccessError(f'Owner {owner_id!r} cannot invoke tools on MCP server {server_id!r}')

        state.limiter.acquire(server_id)
        await self._ctx.events.serial(
            'mcp/invoke',
            {'server_id': server_id, 'tool_name': tool_name, 'owner_id': owner_id, 'run_id': run_id},
        )
        return await asyncio.wait_for(
            state.session.call_tool(tool_name, dict(arguments)),
            timeout=state.timeout_s,
        )


class McpBridgePlugin:
    """Plugin providing MCP_SERVICE and mounting each configured MCP server in its own ForkScope."""

    name: str = 'mcp-bridge'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount McpBridgeService and spawn one child ForkScope per configured server."""
        resolved = _resolve_config(config)
        service = McpBridgeService(ctx=ctx, config=resolved)
        ctx.provide(MCP_SERVICE, service)
        for server_cfg in resolved.servers:
            await service.mount_server(server_cfg)


assert isinstance(McpBridgeService(ctx=None, config=McpBridgeConfig()), McpService)  # type: ignore[arg-type]
