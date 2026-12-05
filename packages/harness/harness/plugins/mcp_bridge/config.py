from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from harness.seams.mcp import McpServerConfig, McpTransport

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
