from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from harness.plugins.core_tools.ssrf import DnsResolver

_MAX_FETCH_BYTES = 2 * 1024 * 1024


SearchFn = Callable[[str, int], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class CoreToolsConfig:
    """Configuration for CoreToolsPlugin."""

    http_client: httpx.AsyncClient | None = None
    search_fn: SearchFn | None = None
    dns_resolver: DnsResolver | None = None
    web_timeout_s: float = 15.0
    max_fetch_bytes: int = _MAX_FETCH_BYTES
    respect_policy_allow_network: bool = False


def _resolve_config(config: Any) -> CoreToolsConfig:
    if config is None:
        return CoreToolsConfig()
    if isinstance(config, CoreToolsConfig):
        return config
    if isinstance(config, Mapping):
        return CoreToolsConfig(
            http_client=config.get('http_client'),
            search_fn=config.get('search_fn'),
            dns_resolver=config.get('dns_resolver'),
            web_timeout_s=float(config.get('web_timeout_s', 15.0)),
            max_fetch_bytes=int(config.get('max_fetch_bytes', _MAX_FETCH_BYTES)),
            respect_policy_allow_network=bool(config.get('respect_policy_allow_network', False)),
        )
    raise TypeError(f'Unsupported CoreToolsPlugin config: {type(config).__name__}')
