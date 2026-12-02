"""Tests for LocalHostExecutionPlugin and DockerSandboxExecutionPlugin."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from harness.kernel import Context
from harness.plugins.execution import (
    DockerSandboxConfig,
    DockerSandboxExecutionPlugin,
    ExecutionPolicyError,
    LocalHostConfig,
    LocalHostExecutionPlugin,
    PathEscapeError,
)
from harness.plugins.execution.docker_sandbox import SANDBOX_TOKEN_HEADER as HEADER_NAME
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE, ExecutionPolicy


async def test_local_host_fs_confinement_forbidden_and_symlinks(
    app_ctx: Context,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / 'workspace'
    outside = tmp_path / 'outside'
    ws.mkdir()
    outside.mkdir()
    (outside / 'secret.txt').write_text('top-secret', encoding='utf-8')
    (ws / '.env').write_text('API_KEY=secret', encoding='utf-8')
    (ws / 'certs').mkdir()
    (ws / 'certs' / 'dev.pem').write_text('PRIVATE', encoding='utf-8')
    (ws / 'hello.txt').write_text('line1\nline2\nline3\n', encoding='utf-8', newline='\n')

    await app_ctx.plugin(
        LocalHostExecutionPlugin(),
        LocalHostConfig(mode='workspace-write', root=str(ws), forbidden_patterns=('.env', '.env.*', '*.pem')),
    )
    fs = app_ctx.get(FILESYSTEM_SERVICE)

    # Read, offset/limit, write, surgical edit_with_diff
    assert await fs.read('hello.txt') == 'line1\nline2\nline3\n'
    assert await fs.read('hello.txt', offset=1, limit=1) == 'line2\n'

    stat = await fs.write('sub/note.txt', 'alpha\nbeta\n')
    assert stat.path == 'sub/note.txt'
    edit_stat, diff = await fs.edit_with_diff('sub/note.txt', 'beta', 'gamma')
    assert edit_stat.path == 'sub/note.txt'
    assert '-beta\n+gamma\n' in diff

    with pytest.raises(ValueError, match='not found'):
        await fs.edit('sub/note.txt', 'missing', 'x')

    # Traversal and outside absolute paths blocked
    with pytest.raises(PathEscapeError):
        await fs.read('../outside/secret.txt')
    with pytest.raises(PathEscapeError):
        await fs.read(str(outside / 'secret.txt'))
    with pytest.raises(PathEscapeError):
        await fs.write('../escape.txt', 'bad')

    # Forbidden patterns blocked on direct access and excluded from glob/grep/list
    with pytest.raises(ExecutionPolicyError):
        await fs.read('.env')
    with pytest.raises(ExecutionPolicyError):
        await fs.write('.env.local', 'X=1')
    with pytest.raises(ExecutionPolicyError):
        await fs.read('certs/dev.pem')

    listed = {entry.name for entry in await fs.list_dir('.')}
    assert '.env' not in listed
    assert 'hello.txt' in listed

    # Real junction / symlink escape blocked
    escape_link = ws / 'escape_dir'
    try:
        os.symlink(outside, escape_link, target_is_directory=True)
    except OSError:
        if sys.platform == 'win32':
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(escape_link), str(outside)], check=True)
        else:
            raise
    with pytest.raises(PathEscapeError):
        await fs.read('escape_dir/secret.txt')
    assert 'escape_dir/secret.txt' not in await fs.glob('**/*')

    # Also verify symlink check with monkeypatched is_symlink
    fake_link = ws / 'sym.txt'
    fake_link.write_text('placeholder', encoding='utf-8')
    orig_is_symlink = Path.is_symlink
    orig_realpath = os.path.realpath

    def _fake_is_symlink(self: Path) -> bool:
        if self.name == 'sym.txt':
            return True
        return orig_is_symlink(self)

    def _fake_realpath(p: str | os.PathLike[str]) -> str:
        if Path(p).name == 'sym.txt':
            return str(outside / 'secret.txt')
        return orig_realpath(p)

    monkeypatch.setattr(Path, 'is_symlink', _fake_is_symlink)
    monkeypatch.setattr(os.path, 'realpath', _fake_realpath)
    with pytest.raises(PathEscapeError):
        await fs.read('sym.txt')


async def test_local_host_gitignore_glob_grep_and_readonly_mode(app_ctx: Context, tmp_path: Path) -> None:
    (tmp_path / '.gitignore').write_text('ignored_dir/\n*.log\n', encoding='utf-8')
    (tmp_path / 'ignored_dir').mkdir()
    (tmp_path / 'ignored_dir' / 'skip.py').write_text('needle\n', encoding='utf-8')
    (tmp_path / 'app.log').write_text('needle\n', encoding='utf-8')
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src' / 'main.py').write_text('def greet():\n    return "needle"\n', encoding='utf-8')

    await app_ctx.plugin(LocalHostExecutionPlugin(), LocalHostConfig(mode='read-only', root=str(tmp_path)))
    fs = app_ctx.get(FILESYSTEM_SERVICE)
    shell = app_ctx.get(SHELL_SERVICE)

    assert await fs.glob('**/*.py') == ('src/main.py',)
    matches = await fs.grep('needle')
    assert len(matches) == 1
    assert matches[0].path == 'src/main.py'
    assert matches[0].line_number == 2

    with pytest.raises(ValueError, match='Invalid regex'):
        await fs.grep('[unclosed')

    # Read-only fails closed for write, edit, and shell
    with pytest.raises(ExecutionPolicyError):
        await fs.write('new.txt', 'data')
    with pytest.raises(ExecutionPolicyError):
        await fs.edit('src/main.py', 'needle', 'other')
    with pytest.raises(ExecutionPolicyError):
        await shell.exec([sys.executable, '-c', 'print(1)'])


async def test_local_host_shell_exec_timeout_cancel_and_background(app_ctx: Context, tmp_path: Path) -> None:
    await app_ctx.plugin(
        LocalHostExecutionPlugin(),
        LocalHostConfig(mode='workspace-write', root=str(tmp_path), timeout_s=2.0),
    )
    shell = app_ctx.get(SHELL_SERVICE)

    # Normal execution with sequence and shell string
    res = await shell.exec([sys.executable, '-c', 'print("ok-seq")'])
    assert res.exit_code == 0
    assert 'ok-seq' in res.stdout
    assert res.timed_out is False

    res_str = await shell.exec('echo ok-shell')
    assert res_str.exit_code == 0
    assert 'ok-shell' in res_str.stdout

    # Allowlisted read-only blocks shell metacharacter chaining
    ro_policy = ExecutionPolicy(mode='read-only', root=str(tmp_path), allowed_commands=('echo',))
    with pytest.raises(ExecutionPolicyError, match='metacharacters'):
        await shell.exec('echo hi && echo pwn', policy=ro_policy)

    # Timeout kills process tree
    to_policy = ExecutionPolicy(mode='workspace-write', root=str(tmp_path), timeout_s=0.3)
    timed = await shell.exec([sys.executable, '-c', 'import time; time.sleep(10)'], policy=to_policy)
    assert timed.timed_out is True

    # Background spawn, poll, kill
    bg = await shell.spawn_background([sys.executable, '-c', 'import time; print("bg", flush=True); time.sleep(10)'])
    assert bg.status == 'running'
    await asyncio.sleep(0.2)
    polled = await shell.poll_background(bg.process_id)
    assert polled.pid is not None
    killed = await shell.kill_background(bg.process_id)
    assert killed.status == 'killed'


async def test_docker_sandbox_execution_client_endpoints_and_fail_closed(app_ctx: Context) -> None:
    seen: list[tuple[str, dict[str, object], str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        seen.append((request.url.path, body, request.headers.get(HEADER_NAME)))
        if request.url.path == '/fs/read':
            return httpx.Response(200, json={'path': body['path'], 'content': 'hello sandbox'})
        if request.url.path == '/fs/write':
            return httpx.Response(200, json={'path': body['path'], 'size': len(body['content'])})
        if request.url.path == '/fs/edit':
            return httpx.Response(200, json={'path': body['path'], 'size': 12, 'replacements': 1})
        if request.url.path == '/fs/list':
            return httpx.Response(
                200,
                json={
                    'entries': [
                        {'path': 'work/a.py', 'type': 'file', 'size': 10},
                        {'path': 'work/b.txt', 'type': 'file', 'size': 5},
                    ]
                },
            )
        if request.url.path == '/fs/search':
            return httpx.Response(
                200,
                json={'matches': [{'path': 'work/a.py', 'line': 3, 'text': 'hit'}]},
            )
        if request.url.path == '/run':
            return httpx.Response(200, json={'exit_code': 0, 'stdout': 'ran\n', 'stderr': '', 'duration_ms': 7})
        return httpx.Response(404, json={'detail': 'not found'})

    client = httpx.AsyncClient(base_url='http://sandbox.local', transport=httpx.MockTransport(handler))
    await app_ctx.plugin(
        DockerSandboxExecutionPlugin(),
        DockerSandboxConfig(
            base_url='http://sandbox.local',
            token='secret-token',
            workspace_id='a' * 64,
            mode='workspace-write',
            client=client,
        ),
    )
    fs = app_ctx.get(FILESYSTEM_SERVICE)
    shell = app_ctx.get(SHELL_SERVICE)

    assert await fs.read('work/a.py') == 'hello sandbox'
    stat = await fs.write('work/new.txt', 'abc')
    assert stat.size_bytes == 3
    edit_stat, diff = await fs.edit_with_diff('work/new.txt', 'abc', 'xyz')
    assert edit_stat.path == 'work/new.txt'
    assert '-abc' in diff and '+xyz' in diff
    assert await fs.glob('*.py') == ('work/a.py',)
    grep_res = await fs.grep('hit')
    assert len(grep_res) == 1 and grep_res[0].line_number == 3
    run_res = await shell.exec('echo hi')
    assert run_res.exit_code == 0 and run_res.stdout == 'ran\n'

    # Every call carried the exact sandbox auth header
    assert len(seen) == 6
    assert all(token == 'secret-token' for _, _, token in seen)

    # Traversal and read-only fail closed BEFORE making HTTP requests
    before_count = len(seen)
    with pytest.raises(PermissionError):
        await fs.read('../etc/passwd')
    with pytest.raises(PermissionError):
        await fs.write('work/x.txt', 'no', policy=ExecutionPolicy(mode='read-only'))
    with pytest.raises(PermissionError):
        await shell.exec('ls', policy=ExecutionPolicy(mode='read-only'))
    assert len(seen) == before_count
    await client.aclose()
