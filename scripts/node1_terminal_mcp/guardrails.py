"""Security guardrails for the Node 1 Terminal MCP server.

Provides:
- Fail-closed Bearer token verification using constant-time comparison.
- Hard denylist blocking core infrastructure and self-destruct shell commands.
- Protected core-infrastructure directory checks for file and cwd operations.
- Output truncation helper to keep MCP tool responses bounded.
"""

from __future__ import annotations

import hmac
import os
import posixpath
import re
from pathlib import Path

PROTECTED_PATHS: tuple[str, ...] = (
    '/home/vietnh/apps/traefik',
    '/home/vietnh/apps/cloudflared-local',
    '/home/vietnh/apps/weai',
)

# Relative suffixes matched inside any /home/<user>/apps/..., ~/apps/..., or $HOME/apps/...
_PROTECTED_APPS_PATTERN = re.compile(
    r'(?:~|\$HOME|\$\{HOME\}|/home/[^/\s"\']+)/apps/(?:traefik|cloudflared-local|weai)(?:/|[\s"\';&|]|$)',
    re.IGNORECASE,
)

# Matches `rm` commands combining recursive (-r/-R/--recursive) and force (-f/--force)
# targeting /, /*, ~, ~/*, $HOME, $HOME/*, ${HOME}, or ${HOME}/*.
_DESTRUCTIVE_RM_PATTERN = re.compile(
    r'(?:^|[;&|(\n]\s*)(?:sudo\s+)?rm\s+'
    r'(?:(?:-[a-zA-Z]*[rR][a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*[rR][a-zA-Z]*)|'
    r'(?:(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\s+(?:-[a-zA-Z]*f[a-zA-Z]*|--force))|'
    r'(?:(?:-[a-zA-Z]*f[a-zA-Z]*|--force)\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)))\s+'
    r'(?:--\s+)?'
    r'(?:["\']?/(?:\*)?["\']?|["\']?~(?:/\*)?["\']?|["\']?\$\{?HOME\}?(?:/\*)?["\']?)'
    r'(?=$|[\s;&|)])',
    re.IGNORECASE,
)

_BLOCKED_COMMAND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('core infra: traefik', re.compile(r'\btraefik\b', re.IGNORECASE)),
    ('core infra: cloudflared', re.compile(r'\bcloudflared\b', re.IGNORECASE)),
    ('core infra: weai-prod/weai-dev', re.compile(r'\bweai-(?:prod|dev)\b', re.IGNORECASE)),
    ('core infra path', _PROTECTED_APPS_PATTERN),
    (
        'destructive rm targeting root or home',
        _DESTRUCTIVE_RM_PATTERN,
    ),
    (
        'host power control',
        re.compile(r'(?:^|[;&|(\n]\s*)(?:sudo\s+)?(?:shutdown|reboot|poweroff)\b', re.IGNORECASE),
    ),
    ('filesystem format (mkfs)', re.compile(r'\bmkfs(?:\.[a-z0-9]+)?\b', re.IGNORECASE)),
    ('raw disk write (dd if=)', re.compile(r'\bdd\b[^;&|\n]*\bif=', re.IGNORECASE)),
    ('docker system prune', re.compile(r'\bdocker\s+system\s+prune\b', re.IGNORECASE)),
    ('docker volume prune', re.compile(r'\bdocker\s+volume\s+prune\b', re.IGNORECASE)),
    ('firewall modification (iptables)', re.compile(r'\biptables\b', re.IGNORECASE)),
    ('firewall modification (ufw)', re.compile(r'\bufw\b', re.IGNORECASE)),
    ('tailscale disconnect', re.compile(r'\btailscale\s+(?:down|logout)\b', re.IGNORECASE)),
)


class CommandBlockedError(ValueError):
    """Raised when a shell command violates the Node 1 hard denylist."""


class PathBlockedError(ValueError):
    """Raised when a filesystem path targets a protected core-infrastructure directory."""


def _normalize_command(command: str) -> str:
    # Collapse shell line continuations so split keywords cannot evade matching.
    return re.sub(r'\\\r?\n', ' ', command)


def check_command_allowed(command: str) -> None:
    """Validate that a shell command does not violate the hard denylist."""
    if not isinstance(command, str) or not command.strip():
        raise CommandBlockedError('Command must be a non-empty string.')

    normalized = _normalize_command(command)
    for reason, pattern in _BLOCKED_COMMAND_RULES:
        if pattern.search(normalized):
            raise CommandBlockedError(f'Blocked by Node 1 guardrail ({reason}).')


def _strip_drive_prefix(path_str: str) -> str:
    if len(path_str) >= 2 and path_str[1] == ':' and path_str[0].isalpha():
        return path_str[2:] or '/'
    return path_str


def _normalize_posix_like(path_str: str) -> str:
    slashed = path_str.replace('\\', '/')
    normalized = posixpath.normpath(slashed)
    return normalized.rstrip('/') or '/'


def check_path_allowed(path: str | Path) -> Path:
    """Resolve a path and reject targets inside protected core-infrastructure directories."""
    raw_str = _normalize_posix_like(str(path))
    resolved = Path(path).expanduser().resolve(strict=False)
    resolved_str = _normalize_posix_like(str(resolved))

    candidates = (
        raw_str,
        _strip_drive_prefix(raw_str),
        resolved_str,
        _strip_drive_prefix(resolved_str),
    )
    for candidate in candidates:
        candidate_lower = candidate.lower()
        for protected in PROTECTED_PATHS:
            protected_lower = protected.lower()
            if candidate_lower == protected_lower or candidate_lower.startswith(f'{protected_lower}/'):
                raise PathBlockedError(f'Blocked by Node 1 guardrail (protected path: {protected}).')

    return resolved


def resolve_user_path(path: str | Path, default_cwd: str | Path) -> Path:
    """Resolve relative paths against default_cwd and enforce protected-path guardrails."""
    base = Path(default_cwd).expanduser().resolve(strict=False)
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = base / target
    return check_path_allowed(target)


def verify_bearer_token(authorization_header: str | None, expected_token: str) -> bool:
    """Verify an HTTP Authorization Bearer header using constant-time comparison.

    Fails closed when expected_token is empty or missing.
    """
    if not expected_token or not expected_token.strip():
        return False
    if not authorization_header:
        return False

    parts = authorization_header.strip().split(' ', 1)
    if len(parts) != 2 or parts[0].lower() != 'bearer':
        return False

    provided = parts[1].strip()
    if not provided:
        return False

    return hmac.compare_digest(provided.encode('utf-8'), expected_token.encode('utf-8'))


def truncate_output(text: str, max_chars: int = 16000) -> tuple[str, bool]:
    """Bound text output length to max_chars, preserving head and tail context."""
    if max_chars <= 0:
        return '', bool(text)
    if len(text) <= max_chars:
        return text, False

    marker = f'\n... [truncated {len(text) - max_chars} chars] ...\n'
    if max_chars <= len(marker) + 2:
        return text[:max_chars], True

    remaining = max_chars - len(marker)
    head_len = int(remaining * 0.7)
    tail_len = remaining - head_len
    return f'{text[:head_len]}{marker}{text[-tail_len:]}', True


def get_configured_token(env: dict[str, str] | None = None) -> str:
    """Read NODE1_MCP_TOKEN from the given mapping or process environment."""
    source = os.environ if env is None else env
    return (source.get('NODE1_MCP_TOKEN') or '').strip()
