"""Execution policy, configuration, errors, and strict workspace path confinement."""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.seams.execution import ExecutionMode, ExecutionPolicy

DEFAULT_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    '.env',
    '.env.*',
    '*.pem',
    '*.key',
    '*.p12',
    '*.pfx',
    'id_rsa',
    'id_rsa.*',
    'id_ed25519',
    'id_ed25519.*',
    '.ssh/*',
    '.aws/*',
    '.npmrc',
    '.pypirc',
)

MAX_READ_FILE_BYTES = 5 * 1024 * 1024
MAX_GREP_FILE_BYTES = 2 * 1024 * 1024
MAX_SHELL_OUTPUT_BYTES = 1024 * 1024


class ExecutionPolicyError(PermissionError):
    """Raised when an operation violates ExecutionPolicy or forbidden path rules."""


class PathEscapeError(PermissionError):
    """Raised when a path escapes the configured workspace root via traversal or symlink."""


@dataclass(frozen=True, slots=True)
class LocalHostConfig:
    """Configuration for LocalHostExecutionPlugin."""

    mode: ExecutionMode = 'read-only'
    root: str = '.'
    timeout_s: float = 30.0
    allow_network: bool = False
    allowed_commands: tuple[str, ...] = ()
    forbidden_patterns: tuple[str, ...] = DEFAULT_FORBIDDEN_PATTERNS
    respect_gitignore: bool = True
    lock_root: bool = False
    windows_shell: str = 'powershell'
    max_file_bytes: int = MAX_READ_FILE_BYTES
    max_output_bytes: int = MAX_SHELL_OUTPUT_BYTES


def _config_from_mapping(config: Mapping[str, Any]) -> LocalHostConfig:
    raw_forbidden = config.get('forbidden_patterns')
    forbidden = tuple(str(p) for p in raw_forbidden) if raw_forbidden is not None else DEFAULT_FORBIDDEN_PATTERNS
    raw_allowed = config.get('allowed_commands', ())
    return LocalHostConfig(
        mode=config.get('mode', 'read-only'),
        root=str(config.get('root', '.')),
        timeout_s=float(config.get('timeout_s', 30.0)),
        allow_network=bool(config.get('allow_network', False)),
        allowed_commands=tuple(str(c) for c in raw_allowed),
        forbidden_patterns=forbidden,
        respect_gitignore=bool(config.get('respect_gitignore', True)),
        lock_root=bool(config.get('lock_root', False)),
        windows_shell=str(config.get('windows_shell', 'powershell')),
        max_file_bytes=int(config.get('max_file_bytes', MAX_READ_FILE_BYTES)),
        max_output_bytes=int(config.get('max_output_bytes', MAX_SHELL_OUTPUT_BYTES)),
    )


def resolve_config(config: Any) -> LocalHostConfig:
    """Normalize raw plugin config into a LocalHostConfig instance."""
    if config is None:
        return LocalHostConfig()
    if isinstance(config, LocalHostConfig):
        return config
    if isinstance(config, ExecutionPolicy):
        return LocalHostConfig(
            mode=config.mode,
            root=config.root,
            timeout_s=config.timeout_s,
            allow_network=config.allow_network,
            allowed_commands=config.allowed_commands,
        )
    if isinstance(config, (str, Path)):
        return LocalHostConfig(root=str(config))
    if isinstance(config, Mapping):
        return _config_from_mapping(config)
    raise TypeError(f'Unsupported LocalHostExecutionPlugin config: {type(config).__name__}')


def effective_policy(base: LocalHostConfig, override: ExecutionPolicy | None) -> ExecutionPolicy:
    """Merge per-call ExecutionPolicy override onto LocalHostConfig, enforcing lock_root."""
    if override is None:
        return ExecutionPolicy(
            mode=base.mode,
            root=base.root,
            timeout_s=base.timeout_s,
            allow_network=base.allow_network,
            allowed_commands=base.allowed_commands,
        )
    root = override.root if override.root != '.' else base.root
    if base.lock_root:
        base_real = Path(os.path.realpath(base.root))
        override_real = Path(os.path.realpath(root))
        if not override_real.is_relative_to(base_real):
            raise PathEscapeError(f'Policy root {root!r} escapes locked workspace root')
    return ExecutionPolicy(
        mode=override.mode,
        root=root,
        timeout_s=override.timeout_s,
        allow_network=override.allow_network,
        allowed_commands=override.allowed_commands or base.allowed_commands,
    )


def matches_forbidden(rel_posix: str, name: str, patterns: tuple[str, ...]) -> bool:
    """Return True when relative path or basename matches a forbidden secret pattern."""
    if rel_posix == '.':
        return False
    lowered_rel = rel_posix.lower()
    lowered_name = name.lower()
    for pat in patterns:
        norm_pat = pat.replace('\\', '/').lstrip('/').lower()
        if fnmatch.fnmatchcase(lowered_name, norm_pat) or fnmatch.fnmatchcase(lowered_rel, norm_pat):
            return True
    return False


def validate_logical_candidate(root_real: Path, raw_path: str) -> Path:
    """Normalize raw_path and verify it does not logically traverse outside root_real."""
    if not isinstance(raw_path, str) or not raw_path.strip() or '\x00' in raw_path:
        raise PathEscapeError(f'Invalid path: {raw_path!r}')
    candidate_in = Path(raw_path)
    if candidate_in.is_absolute():
        norm = Path(os.path.normpath(str(candidate_in)))
    else:
        if candidate_in.drive:
            raise PathEscapeError(f'Drive-relative path not allowed: {raw_path!r}')
        norm = Path(os.path.normpath(os.path.join(str(root_real), raw_path)))
    if not norm.is_relative_to(root_real):
        raise PathEscapeError(f'Path {raw_path!r} traverses outside workspace root')
    return norm


def is_link_or_junction(path: Path) -> bool:
    """Return True if path is a POSIX/Windows symlink or Windows directory junction."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, 'is_junction', None)
    return bool(is_junction()) if callable(is_junction) else False


def check_ancestors_no_escape(root_real: Path, logical_target: Path) -> None:
    """Walk ancestor segments from root_real to logical_target and block escaping symlinks/junctions."""
    rel = logical_target.relative_to(root_real)
    cur = root_real
    for part in rel.parts:
        cur = cur / part
        if is_link_or_junction(cur):
            link_real = Path(os.path.realpath(cur))
            if not link_real.is_relative_to(root_real):
                raise PathEscapeError(f'Symlink {cur} escapes workspace root')


def resolve_confined_path(
    root: str | Path,
    raw_path: str,
    *,
    forbidden_patterns: tuple[str, ...],
    check_forbidden: bool = True,
) -> tuple[Path, Path, str]:
    """Resolve raw_path within root, checking traversal, symlinks/junctions, and forbidden patterns."""
    root_real = Path(os.path.realpath(root))
    logical = validate_logical_candidate(root_real, raw_path)
    check_ancestors_no_escape(root_real, logical)

    real_target = Path(os.path.realpath(logical))
    if not real_target.is_relative_to(root_real):
        raise PathEscapeError(f'Resolved path {raw_path!r} escapes workspace root')

    logical_rel = logical.relative_to(root_real).as_posix() if logical != root_real else '.'
    real_rel = real_target.relative_to(root_real).as_posix() if real_target != root_real else '.'

    if check_forbidden and (
        matches_forbidden(logical_rel, logical.name, forbidden_patterns)
        or matches_forbidden(real_rel, real_target.name, forbidden_patterns)
    ):
        raise ExecutionPolicyError(f'Access to forbidden path {real_rel!r} is denied')

    return root_real, real_target, real_rel
