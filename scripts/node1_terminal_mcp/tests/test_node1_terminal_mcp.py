"""Tests for Node 1 Terminal MCP server (auth, guardrails, tools, and Streamable HTTP)."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

# Make sibling module importable whether pytest runs from repo root or this directory.
SERVER_DIR = Path(__file__).resolve().parent.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from guardrails import (  # noqa: E402
    CommandBlockedError,
    PathBlockedError,
    check_command_allowed,
    check_path_allowed,
    truncate_output,
    verify_bearer_token,
)
from server import ServerConfig, _atomic_write_text, create_app  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class _RunningServer:
    def __init__(self, app, host: str = '127.0.0.1') -> None:
        self.host = host
        self.port = _free_port()
        self.url = f'http://{self.host}:{self.port}/mcp'
        self._config = uvicorn.Config(app, host=self.host, port=self.port, log_level='warning')
        self._server = uvicorn.Server(self._config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> _RunningServer:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self._server.started:
            raise RuntimeError('Test uvicorn server failed to start')
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == '/ok':
            body = b'{"status":"healthy"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b'internal error'
            self.send_response(500)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


@pytest.fixture()
def health_server():
    port = _free_port()
    srv = HTTPServer(('127.0.0.1', port), _HealthHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        srv.shutdown()
        srv.server_close()


def test_verify_bearer_token_fail_closed_and_exact_match() -> None:
    secret = 'super-secret-node1-token'
    assert verify_bearer_token(f'Bearer {secret}', '') is False
    assert verify_bearer_token(f'Bearer {secret}', '   ') is False
    assert verify_bearer_token(None, secret) is False
    assert verify_bearer_token('', secret) is False
    assert verify_bearer_token(f'Basic {secret}', secret) is False
    assert verify_bearer_token('Bearer ', secret) is False
    assert verify_bearer_token('Bearer wrong-token', secret) is False
    assert verify_bearer_token(f'Bearer {secret}extra', secret) is False
    assert verify_bearer_token(f'Bearer {secret}', secret) is True
    assert verify_bearer_token(f'bearer {secret}', secret) is True


@pytest.mark.parametrize(
    'blocked_cmd',
    [
        'docker restart traefik',
        'docker stop cloudflared',
        'docker logs cloudflared-local',
        'docker rm -f weai-prod',
        'docker exec -it weai-dev-db psql',
        'ls /home/vietnh/apps/traefik',
        'cat /home/vietnh/apps/cloudflared-local/config.yml',
        'rm -rf /home/vietnh/apps/weai',
        'cat ~/apps/weai/.env',
        'cat $HOME/apps/traefik/traefik.yml',
        'bash -c "docker restart traefik"',
        'rm -rf /',
        'rm -rf /*',
        'rm -rf ~',
        'rm -fr ~/*',
        'rm -r -f /',
        'rm --recursive --force /',
        'rm -rf $HOME',
        'sudo rm -rf /',
        'shutdown -h now',
        'reboot',
        'sudo poweroff',
        'mkfs.ext4 /dev/sda1',
        'dd if=/dev/zero of=/dev/sda',
        'dd bs=4M if=/dev/zero of=/dev/sdb',
        'docker system prune -af',
        'docker volume prune -f',
        'iptables -F',
        'ufw disable',
        'tailscale down',
        'tailscale logout',
    ],
)
def test_denylist_blocks_core_infra_and_destructive_commands(blocked_cmd: str) -> None:
    with pytest.raises(CommandBlockedError):
        check_command_allowed(blocked_cmd)


@pytest.mark.parametrize(
    'allowed_cmd',
    [
        'git status',
        'git add -A && git commit -m "cap nhat giao dien" && git push origin main',
        'git revert --no-edit HEAD',
        'gh pr list',
        'gh repo view',
        'docker compose up -d --build',
        'docker compose logs --tail=50',
        'docker compose ps',
        'docker ps',
        'npm run build',
        'rm -rf node_modules',
        'rm -rf ./dist',
        'python3 -m py_compile app.py',
        'curl -sS -o /dev/null -w "%{http_code}" http://127.0.0.1:3000',
    ],
)
def test_denylist_allows_normal_app_workflows(allowed_cmd: str) -> None:
    check_command_allowed(allowed_cmd)


@pytest.mark.parametrize(
    'blocked_path',
    [
        '/home/vietnh/apps/traefik',
        '/home/vietnh/apps/traefik/config/dynamic.yml',
        '/home/vietnh/apps/cloudflared-local/config.yml',
        '/home/vietnh/apps/weai/.env',
        '/home/vietnh/apps/thai-qlkh/../weai/.env',
    ],
)
def test_check_path_allowed_blocks_protected_dirs(blocked_path: str) -> None:
    with pytest.raises(PathBlockedError):
        check_path_allowed(blocked_path)


def test_truncate_output_bounds_large_text() -> None:
    short, truncated = truncate_output('hello', 100)
    assert short == 'hello'
    assert truncated is False

    big = 'A' * 500 + 'B' * 500
    result, truncated = truncate_output(big, 200)
    assert truncated is True
    assert len(result) <= 200
    assert 'truncated' in result
    assert result.startswith('A')
    assert result.endswith('B')


def test_atomic_write_text_sets_0644_for_new_and_preserves_existing_mode(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / 'site' / 'index.html'
    chmod_calls: list[tuple[str, int]] = []
    real_chmod = os.chmod

    def _recording_chmod(path, mode):
        chmod_calls.append((str(path), stat.S_IMODE(mode)))
        if os.name == 'posix':
            return real_chmod(path, mode)
        return None

    import server as server_mod

    fake_os = type('FakeOS', (), {'name': 'posix', 'chmod': staticmethod(_recording_chmod), 'fdopen': os.fdopen, 'replace': os.replace, 'unlink': os.unlink})
    monkeypatch.setattr(server_mod, 'os', fake_os)

    # New file gets 0o644 (readable by nginx worker inside container)
    _atomic_write_text(target, '<h1>hi</h1>\n')
    assert len(chmod_calls) == 1
    assert chmod_calls[0][1] == 0o644

    # Existing file preserves its current mode
    expected_mode = stat.S_IMODE(target.stat().st_mode)
    if real_os_is_posix := (os.name == 'posix'):
        real_chmod(target, 0o755)
        expected_mode = 0o755
    _atomic_write_text(target, '<h1>updated</h1>\n')
    assert len(chmod_calls) == 2
    assert chmod_calls[1][1] == expected_mode
    if real_os_is_posix:
        assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert target.read_text(encoding='utf-8') == '<h1>updated</h1>\n'


def test_http_auth_fail_closed_when_token_missing(tmp_path: Path) -> None:
    config = ServerConfig(token='', host='127.0.0.1', default_cwd=str(tmp_path))
    app = create_app(config)
    with _RunningServer(app) as srv:
        with httpx2.Client(timeout=5) as client:
            resp = client.post(srv.url, json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
            assert resp.status_code == 503
            assert resp.json()['error'] == 'server_misconfigured'


def test_http_auth_rejects_missing_and_invalid_bearer(tmp_path: Path) -> None:
    config = ServerConfig(token='secret-test-token', host='127.0.0.1', default_cwd=str(tmp_path))
    app = create_app(config)
    with _RunningServer(app) as srv:
        with httpx2.Client(timeout=5) as client:
            r_missing = client.post(srv.url, json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
            assert r_missing.status_code == 401
            assert r_missing.headers.get('www-authenticate') == 'Bearer'

            r_bad = client.post(
                srv.url,
                headers={'Authorization': 'Bearer wrong'},
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'},
            )
            assert r_bad.status_code == 401

            r_scheme = client.post(
                srv.url,
                headers={'Authorization': 'Basic secret-test-token'},
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'},
            )
            assert r_scheme.status_code == 401


def _parse_tool_payload(result) -> dict:
    assert result.content, 'Expected non-empty MCP tool content'
    text = result.content[0].text
    return json.loads(text)


def test_streamable_http_mcp_list_and_invoke_tools(tmp_path: Path, health_server: str) -> None:
    token = 'node1-e2e-token-123456'
    config = ServerConfig(token=token, host='127.0.0.1', default_cwd=str(tmp_path), max_output_chars=1000)
    app = create_app(config)

    async def _run() -> None:
        async with httpx2.AsyncClient(
            headers={'Authorization': f'Bearer {token}'},
            timeout=httpx2.Timeout(15, read=30),
        ) as http_client:
            async with Client(streamable_http_client(srv.url, http_client=http_client)) as client:
                listing = await client.list_tools()
                names = {tool.name for tool in listing.tools}
                assert names == {
                    'run_shell',
                    'read_file',
                    'write_file',
                    'edit_file',
                    'list_directory',
                    'check_http_health',
                }

                # write_file + read_file + edit_file
                w_res = _parse_tool_payload(
                    await client.call_tool('write_file', {'path': 'app/hello.txt', 'content': 'line1\nhello world\nline3\n'})
                )
                assert w_res['ok'] is True
                assert w_res['created'] is True

                r_res = _parse_tool_payload(
                    await client.call_tool('read_file', {'path': 'app/hello.txt', 'start_line': 1, 'end_line': 2})
                )
                assert r_res['ok'] is True
                assert r_res['total_lines'] == 3
                assert '2: hello world' in r_res['content']

                e_res = _parse_tool_payload(
                    await client.call_tool(
                        'edit_file',
                        {'path': 'app/hello.txt', 'target': 'hello world', 'replacement': 'xin chao'},
                    )
                )
                assert e_res['ok'] is True
                assert e_res['replaced'] == 1

                # Ambiguous/missing edit_file returns clean error
                e_miss = _parse_tool_payload(
                    await client.call_tool(
                        'edit_file',
                        {'path': 'app/hello.txt', 'target': 'does-not-exist', 'replacement': 'x'},
                    )
                )
                assert e_miss['ok'] is False

                # list_directory skips .git / node_modules
                (tmp_path / 'node_modules' / 'pkg').mkdir(parents=True)
                (tmp_path / 'node_modules' / 'pkg' / 'index.js').write_text('x', encoding='utf-8')
                l_res = _parse_tool_payload(await client.call_tool('list_directory', {'path': '.', 'max_depth': 3}))
                assert l_res['ok'] is True
                assert 'app/hello.txt' in l_res['entries']
                assert 'node_modules/ [skipped]' in l_res['entries']
                assert 'index.js' not in l_res['entries']

                # run_shell allowed command
                s_ok = _parse_tool_payload(await client.call_tool('run_shell', {'command': 'echo node1-ok'}))
                assert s_ok['ok'] is True
                assert 'node1-ok' in s_ok['stdout']

                # run_shell blocked command
                s_blk = _parse_tool_payload(await client.call_tool('run_shell', {'command': 'docker restart traefik'}))
                assert s_blk['ok'] is False
                assert s_blk['blocked'] is True

                # Protected path blocked on read_file
                p_blk = _parse_tool_payload(
                    await client.call_tool('read_file', {'path': '/home/vietnh/apps/weai/.env'})
                )
                assert p_blk['ok'] is False
                assert p_blk['blocked'] is True

                # check_http_health against local server
                h_ok = _parse_tool_payload(
                    await client.call_tool('check_http_health', {'url': f'{health_server}/ok', 'timeout_seconds': 5})
                )
                assert h_ok['ok'] is True
                assert h_ok['status_code'] == 200
                assert 'healthy' in h_ok['body_excerpt']

                h_err = _parse_tool_payload(
                    await client.call_tool('check_http_health', {'url': f'{health_server}/fail', 'timeout_seconds': 5})
                )
                assert h_err['ok'] is False
                assert h_err['status_code'] == 500

                h_bad = _parse_tool_payload(
                    await client.call_tool('check_http_health', {'url': 'file:///etc/passwd'})
                )
                assert h_bad['ok'] is False

    with _RunningServer(app) as srv:
        asyncio.run(_run())
