"""Storage exception hierarchy and configuration for SqliteStoragePlugin."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class StorageError(RuntimeError):
    """Base error raised by SqliteStorageStore."""


class StorageAccessError(StorageError, PermissionError):
    """Raised when an owner_id does not match the persisted resource owner."""


class SessionNotFoundError(StorageError, KeyError):
    """Raised when referencing a session_id that does not exist."""


class RunNotFoundError(StorageError, KeyError):
    """Raised when referencing a run_id that does not exist."""


class BindingMismatchError(StorageError, ValueError):
    """Raised when a ConversationEngineBinding or RunBinding conflicts with persisted state."""


class IdempotencyConflictError(StorageError, ValueError):
    """Raised when an idempotency key or unique invocation key is reused with different inputs."""


class QuarantinedInvocationError(StorageError):
    """Raised when execution or transition is blocked by an outcome_unknown tool invocation."""


class LeaseConflictError(StorageError):
    """Raised when attempting to acquire a lease currently held by another active owner."""


class StaleFenceError(StorageError):
    """Raised when a lease heartbeat or status update carries an expired or stale fencing token."""


@dataclass(frozen=True, slots=True)
class SqliteStorageConfig:
    """Configuration for SqliteStoragePlugin."""

    db_path: str | Path = '.harness/state.sqlite3'
    busy_timeout_ms: int = 5000


def resolve_config(config: Any) -> SqliteStorageConfig:
    """Normalize raw plugin config into a SqliteStorageConfig instance."""
    if config is None:
        return SqliteStorageConfig()
    if isinstance(config, SqliteStorageConfig):
        return config
    if isinstance(config, (str, Path)):
        return SqliteStorageConfig(db_path=config)
    if isinstance(config, Mapping):
        raw_path = config.get('db_path', config.get('path', '.harness/state.sqlite3'))
        timeout = int(config.get('busy_timeout_ms', 5000))
        return SqliteStorageConfig(db_path=raw_path, busy_timeout_ms=timeout)
    raise TypeError(f'Unsupported SqliteStoragePlugin config: {type(config).__name__}')
