"""Standalone Streamable HTTP Terminal MCP server for Node 1.

Compatible with WeAI's MCPClient (mcp==2.3.0, streamable_http_client).
Run directly on Node 1 (vietnh-ThinkCentre-M93p) bound to its Tailscale IP.

Environment variables:
  NODE1_MCP_TOKEN       Required Bearer token (fail-closed if unset/empty).
  MCP_HOST              Bind host (default: 127.0.0.1). Set to Tailscale IP on Node 1.
  MCP_PORT              Bind port (default: 8790).
  MCP_PATH              Streamable HTTP endpoint path (default: /mcp).
  MCP_DEFAULT_CWD       Default workspace directory (default: /home/vietnh/apps/thai-qlkh).
  MCP_MAX_OUTPUT_CHARS  Max characters per bounded output field (default: 16000).
  MCP_DEFAULT_TIMEOUT   Default shell timeout in seconds (default: 120).
  MCP_MAX_TIMEOUT       Hard max shell timeout in seconds (default: 600).
  MCP_ALLOWED_HOSTS     Optional comma-separated extra Host headers (use '*' to disable check).
  MCP_LOG_LEVEL         Uvicorn log level (default: info).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from .guardrails import (
        CommandBlockedError,
        PathBlockedError,
        check_command_allowed,
        get_configured_token,
        resolve_user_path,
        truncate_output,
        verify_bearer_token,
    )
except ImportError:
    from guardrails import (  # type: ignore[no-redef]
        CommandBlockedError,
        PathBlockedError,
        check_command_allowed,
        get_configured_token,
        resolve_user_path,
        truncate_output,
        verify_bearer_token,
    )

SKIPPED_DIRS = frozenset({'.git', 'node_modules', '__pycache__', '.venv', 'venv', '.next', 'dist', 'build'})
MAX_READ_LINES = 1000
MAX_LIST_ENTRIES = 500
MAX_HEALTH_BODY_CHARS = 1000


@dataclass(frozen=True)
class ServerConfig:
    token: str
    host: str = '127.0.0.1'
    port: int = 8790
    path: str = '/mcp'
    default_cwd: str = '/home/vietnh/apps/thai-qlkh'
    max_output_chars: int = 16000
    default_timeout: int = 120
    max_timeout: int = 600
    allowed_hosts: tuple[str, ...] = ()
    stateless_http: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ServerConfig:
        source = os.environ if env is None else env
        raw_hosts = (source.get('MCP_ALLOWED_HOSTS') or '').strip()
        extra_hosts = tuple(item.strip() for item in raw_hosts.split(',') if item.strip())
        path = (source.get('MCP_PATH') or '/mcp').strip()
        if not path.startswith('/'):
            path = f'/{path}'
        return cls(
            token=get_configured_token(source),
            host=(source.get('MCP_HOST') or '127.0.0.1').strip(),
            port=int(source.get('MCP_PORT') or '8790'),
            path=path,
            default_cwd=(source.get('MCP_DEFAULT_CWD') or '/home/vietnh/apps/thai-qlkh').strip(),
            max_output_chars=max(512, int(source.get('MCP_MAX_OUTPUT_CHARS') or '16000')),
            default_timeout=max(1, int(source.get('MCP_DEFAULT_TIMEOUT') or '120')),
            max_timeout=max(1, int(source.get('MCP_MAX_TIMEOUT') or '600')),
            allowed_hosts=extra_hosts,
            stateless_http=(source.get('MCP_STATELESS_HTTP') or '').strip().lower() in {'1', 'true', 'yes'},
        )


class BearerAuthMiddleware:
    """Pure-ASGI Bearer auth middleware (never buffers SSE streams, fails closed)."""

    def __init__(self, app: ASGIApp, expected_token: str) -> None:
        self.app = app
        self.expected_token = expected_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        if not self.expected_token or not self.expected_token.strip():
            response = JSONResponse(
                {'error': 'server_misconfigured', 'detail': 'NODE1_MCP_TOKEN is not configured.'},
                status_code=503,
            )
            await response(scope, receive, send)
            return

        auth_header: str | None = None
        for key, value in scope.get('headers') or ():
            if key.lower() == b'authorization':
                auth_header = value.decode('latin-1', errors='replace')
                break

        if not verify_bearer_token(auth_header, self.expected_token):
            response = JSONResponse(
                {'error': 'unauthorized', 'detail': 'Valid Bearer token required.'},
                status_code=401,
                headers={'WWW-Authenticate': 'Bearer'},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _json_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _build_shell_argv(command: str) -> list[str]:
    if os.name == 'posix':
        return ['/bin/bash', '-lc', command]
    return [os.environ.get('COMSPEC', 'cmd.exe'), '/c', command]


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(prefix='.node1_mcp_', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(content)
        if os.name == 'posix':
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_transport_security(config: ServerConfig) -> TransportSecuritySettings:
    if '*' in config.allowed_hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)

    hosts = ['127.0.0.1:*', '127.0.0.1', 'localhost:*', 'localhost', '[::1]:*', '[::1]']
    if config.host not in {'0.0.0.0', '::', '127.0.0.1', 'localhost', '::1'}:
        formatted = f'[{config.host}]' if ':' in config.host and not config.host.startswith('[') else config.host
        hosts.extend([f'{formatted}:*', formatted])
    for extra in config.allowed_hosts:
        if extra not in hosts:
            hosts.append(extra)
            if ':' not in extra:
                hosts.append(f'{extra}:*')

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*'],
    )


def create_mcp_server(config: ServerConfig) -> MCPServer:
    """Create and configure the MCPServer instance with all Node 1 terminal tools."""
    server = MCPServer(
        name='node1-terminal',
        title='Node 1 Terminal MCP',
        description='Restricted shell, file, and health-check tools for Node 1 app management.',
        instructions=(
            'Use these tools to inspect, edit, build, deploy, and health-check applications inside '
            f'{config.default_cwd} on Node 1. Core infrastructure (traefik, cloudflared, weai-prod, weai-dev) '
            'and destructive system commands are blocked by server-side guardrails.'
        ),
        version='1.0.0',
    )

    @server.tool(
        name='run_shell',
        description=(
            'Execute a bash command on Node 1 with guardrail checks and bounded output. '
            'Defaults cwd to MCP_DEFAULT_CWD. Core infra and destructive commands are blocked.'
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True),
    )
    async def run_shell(command: str, cwd: str | None = None, timeout_seconds: int = 120) -> str:
        try:
            check_command_allowed(command)
            work_dir = resolve_user_path(cwd, config.default_cwd) if cwd else resolve_user_path('.', config.default_cwd)
        except (CommandBlockedError, PathBlockedError) as exc:
            return _json_text({'ok': False, 'blocked': True, 'error': str(exc)})

        if not work_dir.exists() or not work_dir.is_dir():
            return _json_text({'ok': False, 'error': f'Working directory does not exist: {work_dir}'})

        timeout = max(1, min(int(timeout_seconds or config.default_timeout), config.max_timeout))
        argv = _build_shell_argv(command)
        started = time.monotonic()
        timed_out = False

        popen_kwargs: dict[str, Any] = {
            'cwd': str(work_dir),
            'stdout': asyncio.subprocess.PIPE,
            'stderr': asyncio.subprocess.PIPE,
        }
        if os.name == 'posix':
            popen_kwargs['start_new_session'] = True

        try:
            proc = await asyncio.create_subprocess_exec(*argv, **popen_kwargs)
        except Exception as exc:
            return _json_text({'ok': False, 'cwd': str(work_dir), 'error': f'Failed to start command: {exc}'})

        try:
            raw_stdout, raw_stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            timed_out = True
            if os.name == 'posix':
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            raw_stdout, raw_stderr = await proc.communicate()

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout_text, out_trunc = truncate_output(raw_stdout.decode('utf-8', errors='replace'), config.max_output_chars)
        stderr_text, err_trunc = truncate_output(raw_stderr.decode('utf-8', errors='replace'), config.max_output_chars)
        return _json_text(
            {
                'ok': (not timed_out) and (proc.returncode == 0),
                'exit_code': proc.returncode,
                'cwd': str(work_dir),
                'timed_out': timed_out,
                'duration_ms': duration_ms,
                'stdout': stdout_text,
                'stderr': stderr_text,
                'truncated': out_trunc or err_trunc,
            }
        )

    @server.tool(
        name='read_file',
        description='Read a UTF-8 text file slice with line numbers (max 1000 lines per call).',
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
    )
    def read_file(path: str, start_line: int = 1, end_line: int = 300) -> str:
        try:
            target = resolve_user_path(path, config.default_cwd)
        except PathBlockedError as exc:
            return _json_text({'ok': False, 'blocked': True, 'error': str(exc)})

        if not target.exists():
            return _json_text({'ok': False, 'error': f'File not found: {target}'})
        if not target.is_file():
            return _json_text({'ok': False, 'error': f'Path is not a regular file: {target}'})

        start = max(1, int(start_line))
        end = max(start, int(end_line))
        if end - start + 1 > MAX_READ_LINES:
            end = start + MAX_READ_LINES - 1

        try:
            with target.open('rb') as handle:
                sample = handle.read(4096)
            if b'\x00' in sample:
                return _json_text({'ok': False, 'error': f'Refusing to read binary file: {target}'})

            selected: list[str] = []
            total_lines = 0
            with target.open('r', encoding='utf-8', errors='replace') as handle:
                for lineno, line in enumerate(handle, start=1):
                    total_lines = lineno
                    if start <= lineno <= end:
                        selected.append(f'{lineno}: {line.rstrip(chr(10))}')
        except OSError as exc:
            return _json_text({'ok': False, 'error': f'Failed to read file: {exc}'})

        content, truncated = truncate_output('\n'.join(selected), config.max_output_chars)
        return _json_text(
            {
                'ok': True,
                'path': str(target),
                'start_line': start,
                'end_line': min(end, total_lines) if total_lines else 0,
                'total_lines': total_lines,
                'content': content,
                'truncated': truncated,
            }
        )

    @server.tool(
        name='write_file',
        description='Create or overwrite a UTF-8 text file atomically (parent directories created if needed).',
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False),
    )
    def write_file(path: str, content: str) -> str:
        try:
            target = resolve_user_path(path, config.default_cwd)
        except PathBlockedError as exc:
            return _json_text({'ok': False, 'blocked': True, 'error': str(exc)})

        if target.exists() and target.is_dir():
            return _json_text({'ok': False, 'error': f'Path is a directory: {target}'})

        existed = target.exists()
        try:
            _atomic_write_text(target, content)
        except OSError as exc:
            return _json_text({'ok': False, 'error': f'Failed to write file: {exc}'})

        return _json_text(
            {
                'ok': True,
                'path': str(target),
                'created': not existed,
                'bytes_written': len(content.encode('utf-8')),
                'lines': content.count('\n') + (1 if content else 0),
            }
        )

    @server.tool(
        name='edit_file',
        description='Replace an exact unique target string in a UTF-8 text file.',
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False),
    )
    def edit_file(path: str, target: str, replacement: str) -> str:
        if not target:
            return _json_text({'ok': False, 'error': 'target must be a non-empty string.'})

        try:
            file_path = resolve_user_path(path, config.default_cwd)
        except PathBlockedError as exc:
            return _json_text({'ok': False, 'blocked': True, 'error': str(exc)})

        if not file_path.exists() or not file_path.is_file():
            return _json_text({'ok': False, 'error': f'File not found: {file_path}'})

        try:
            original = file_path.read_text(encoding='utf-8')
        except OSError as exc:
            return _json_text({'ok': False, 'error': f'Failed to read file: {exc}'})

        count = original.count(target)
        if count == 0:
            return _json_text({'ok': False, 'error': f'Target text not found in {file_path}.'})
        if count > 1:
            return _json_text(
                {
                    'ok': False,
                    'error': f'Target text matched {count} times in {file_path}; provide more surrounding context.',
                }
            )

        updated = original.replace(target, replacement, 1)
        try:
            _atomic_write_text(file_path, updated)
        except OSError as exc:
            return _json_text({'ok': False, 'error': f'Failed to save edited file: {exc}'})

        return _json_text(
            {
                'ok': True,
                'path': str(file_path),
                'replaced': 1,
                'old_chars': len(original),
                'new_chars': len(updated),
            }
        )

    @server.tool(
        name='list_directory',
        description='List files and directories up to max_depth (skips noisy dirs like .git and node_modules).',
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
    )
    def list_directory(path: str = '.', max_depth: int = 2) -> str:
        try:
            root = resolve_user_path(path, config.default_cwd)
        except PathBlockedError as exc:
            return _json_text({'ok': False, 'blocked': True, 'error': str(exc)})

        if not root.exists():
            return _json_text({'ok': False, 'error': f'Directory not found: {root}'})
        if not root.is_dir():
            return _json_text({'ok': False, 'error': f'Path is not a directory: {root}'})

        depth_limit = max(1, min(int(max_depth), 5))
        entries: list[str] = []
        capped = False

        def _walk(current: Path, depth: int) -> None:
            nonlocal capped
            if capped or depth > depth_limit:
                return
            try:
                children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return

            for child in children:
                if len(entries) >= MAX_LIST_ENTRIES:
                    capped = True
                    return
                rel = child.relative_to(root).as_posix()
                if child.is_dir():
                    if child.name in SKIPPED_DIRS:
                        entries.append(f'{rel}/ [skipped]')
                        continue
                    entries.append(f'{rel}/')
                    _walk(child, depth + 1)
                else:
                    entries.append(rel)

        _walk(root, 1)
        output, truncated = truncate_output('\n'.join(entries), config.max_output_chars)
        return _json_text(
            {
                'ok': True,
                'path': str(root),
                'max_depth': depth_limit,
                'entry_count': len(entries),
                'entries': output,
                'truncated': truncated or capped,
            }
        )

    @server.tool(
        name='check_http_health',
        description='Perform an HTTP/HTTPS GET health check and return status code, latency, and a bounded excerpt.',
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True),
    )
    async def check_http_health(url: str, timeout_seconds: int = 10) -> str:
        parsed = urlsplit(url.strip())
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
            return _json_text({'ok': False, 'error': 'URL must use http:// or https:// with a valid hostname.'})

        timeout = max(1, min(int(timeout_seconds), 60))
        started = time.monotonic()
        try:
            async with httpx2.AsyncClient(follow_redirects=True, timeout=httpx2.Timeout(timeout)) as client:
                response = await client.get(url.strip())
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return _json_text(
                {
                    'ok': False,
                    'url': url.strip(),
                    'elapsed_ms': elapsed_ms,
                    'error': f'{type(exc).__name__}: {exc}',
                }
            )

        elapsed_ms = int((time.monotonic() - started) * 1000)
        excerpt, truncated = truncate_output(response.text, MAX_HEALTH_BODY_CHARS)
        return _json_text(
            {
                'ok': 200 <= response.status_code < 400,
                'url': url.strip(),
                'final_url': str(response.url),
                'status_code': response.status_code,
                'elapsed_ms': elapsed_ms,
                'content_type': response.headers.get('content-type', ''),
                'body_excerpt': excerpt,
                'truncated': truncated,
            }
        )

    return server


def create_app(config: ServerConfig | None = None) -> ASGIApp:
    """Create the Bearer-protected Streamable HTTP Starlette ASGI app."""
    cfg = config or ServerConfig.from_env()
    mcp_server = create_mcp_server(cfg)
    starlette_app = mcp_server.streamable_http_app(
        streamable_http_path=cfg.path,
        stateless_http=cfg.stateless_http,
        transport_security=_build_transport_security(cfg),
        host=cfg.host,
    )
    return BearerAuthMiddleware(starlette_app, cfg.token)


def main() -> None:
    config = ServerConfig.from_env()
    if not config.token:
        print('ERROR: NODE1_MCP_TOKEN environment variable is required (refusing to start).', file=sys.stderr)
        sys.exit(1)

    app = create_app(config)
    log_level = (os.getenv('MCP_LOG_LEVEL') or 'info').strip().lower()
    uvicorn.run(app, host=config.host, port=config.port, log_level=log_level)


if __name__ == '__main__':
    main()
