from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Any

import httpx
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from harness.plugins.mcp_bridge.config import McpBridgeConfig
from harness.seams.mcp import McpServerConfig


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


async def build_transport(
    config: McpBridgeConfig,
    stack: AsyncExitStack,
    cfg: McpServerConfig,
    creds: Mapping[str, str],
    timeout_s: float,
) -> AbstractAsyncContextManager[Any]:
    custom_factory = config.transport_factories.get(cfg.server_id) or config.transport_factory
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
