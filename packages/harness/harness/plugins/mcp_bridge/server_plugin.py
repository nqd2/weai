from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mcp import ClientSession

from harness.kernel.scope import ForkScope
from harness.plugins.mcp_bridge.config import (
    McpBridgeError,
    McpRateLimitError,
    _coerce_server,
    _server_rate_limit,
    _server_timeout,
)
from harness.plugins.mcp_bridge.transport import build_transport
from harness.seams.mcp import McpServerConfig, McpToolSpec
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService
from harness.seams.types import ToolResultBlock

if TYPE_CHECKING:
    from harness.kernel.context import Context
    from harness.plugins.mcp_bridge.service import McpBridgeService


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
        transport_cm = await build_transport(self._bridge._config, stack, cfg, creds, timeout_s)
        # Anyio transports must enter and exit their cancel scopes in this owner task.
        async with asyncio.timeout(timeout_s):
            opened = await stack.enter_async_context(transport_cm)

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
