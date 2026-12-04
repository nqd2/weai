"""Tests for CoreToolsPlugin (file/shell/artifact/web SSRF/ask_user) and PromptAssemblerPlugin."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness.kernel import Context
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.core_tools.config import CoreToolsConfig
from harness.plugins.core_tools.handlers import UserInputRequiredError
from harness.plugins.core_tools.plugin import CoreToolsPlugin
from harness.plugins.core_tools.ssrf import SsrfBlockedError
from harness.plugins.execution import LocalHostConfig, LocalHostExecutionPlugin
from harness.plugins.prompt_assembler import PromptAssemblerConfig, PromptAssemblerPlugin
from harness.plugins.tool_guard.config import ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.execution import ExecutionPolicy
from harness.seams.prompt import PROMPT_SERVICE, PromptSection
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import ChatMessage, Principal

_PRINCIPAL = Principal(user_id='user-bob')


def _ctx(
    call_id: str = 'c1',
    policy: ExecutionPolicy | None = None,
    metadata: dict[str, Any] | None = None,
) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id='run-core',
        session_id='sess-core',
        call_id=call_id,
        principal=_PRINCIPAL,
        policy=policy,
        metadata=metadata or {},
    )


async def test_core_tools_filesystem_shell_and_ask_user(app_ctx: Context, tmp_path: Path) -> None:
    await app_ctx.plugin(LocalHostExecutionPlugin(), LocalHostConfig(mode='workspace-write', root=str(tmp_path)))
    await app_ctx.plugin(LocalArtifactPlugin(), tmp_path / 'artifacts')
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full', max_output_chars=1200))
    await app_ctx.plugin(CoreToolsPlugin())

    tools = app_ctx.get(TOOL_SERVICE)
    names = {defn.name for defn in tools.list_schemas()}
    assert {
        'read_file',
        'write_file',
        'edit_file',
        'glob_files',
        'grep_files',
        'run_shell',
        'manage_background_task',
        'read_artifact',
        'web_search',
        'web_fetch',
        'ask_user',
    }.issubset(names)

    # write_file, read_file, edit_file (unified diff), glob_files, grep_files
    write_res = await tools.invoke('write_file', {'path': 'src/app.py', 'content': 'x = 1\ny = 2\n'}, _ctx('c1'))
    assert write_res.is_error is False
    edit_res = await tools.invoke(
        'edit_file',
        {'path': 'src/app.py', 'old_text': 'y = 2', 'new_text': 'y = 42'},
        _ctx('c2'),
    )
    assert '-y = 2\n+y = 42\n' in str(edit_res.content)
    read_res = await tools.invoke('read_file', {'path': 'src/app.py'}, _ctx('c3'))
    assert read_res.content == 'x = 1\ny = 42\n'
    glob_res = await tools.invoke('glob_files', {'pattern': '**/*.py'}, _ctx('c4'))
    assert json.loads(str(glob_res.content)) == ['src/app.py']
    grep_res = await tools.invoke('grep_files', {'pattern': 'y = 42'}, _ctx('c5'))
    assert json.loads(str(grep_res.content))[0]['line_number'] == 2

    # run_shell + manage_background_task
    shell_res = await tools.invoke('run_shell', {'command': 'echo harness-shell'}, _ctx('c6'))
    assert json.loads(str(shell_res.content))['exit_code'] == 0
    bg_cmd = f'& "{sys.executable}" -c "import time; time.sleep(5)"' if sys.platform == 'win32' else (
        f'"{sys.executable}" -c "import time; time.sleep(5)"'
    )
    bg_spawn = await tools.invoke(
        'manage_background_task',
        {'action': 'spawn', 'command': bg_cmd},
        _ctx('c7'),
    )
    proc_id = json.loads(str(bg_spawn.content))['process_id']
    bg_kill = await tools.invoke('manage_background_task', {'action': 'kill', 'process_id': proc_id}, _ctx('c8'))
    assert json.loads(str(bg_kill.content))['status'] == 'killed'

    # Output bounding + paginated read_artifact roundtrip
    huge = 'A' * 2500
    await tools.invoke('write_file', {'path': 'big.txt', 'content': huge}, _ctx('c9'))
    big_read = await tools.invoke('read_file', {'path': 'big.txt'}, _ctx('c10'))
    assert big_read.artifact_ref is not None

    collected: list[str] = []
    offset = 0
    for idx in range(5):
        art_res = await tools.invoke(
            'read_artifact',
            {'artifact_id': big_read.artifact_ref.artifact_id, 'offset': offset, 'limit': 800},
            _ctx(f'c11-{idx}'),
        )
        page = json.loads(str(art_res.content))
        collected.append(page['text'])
        if not page['has_more']:
            break
        offset = page['next_offset']
    assert ''.join(collected) == huge

    # ask_user pauses with waiting_user_input, then returns on resume
    with pytest.raises(UserInputRequiredError) as pause_exc:
        await tools.invoke('ask_user', {'question': 'Proceed?', 'options': ['yes', 'no']}, _ctx('c12'))
    assert pause_exc.value.pause_state == 'waiting_user_input'
    assert pause_exc.value.options == ('yes', 'no')

    resumed_ask = await tools.invoke(
        'ask_user',
        {'question': 'Proceed?'},
        _ctx('c12', metadata={'user_input_response': 'yes'}),
    )
    assert json.loads(str(resumed_ask.content))['response'] == 'yes'


async def test_core_tools_web_search_and_strict_ssrf_guard(app_ctx: Context, tmp_path: Path) -> None:
    await app_ctx.plugin(LocalHostExecutionPlugin(), LocalHostConfig(mode='read-only', root=str(tmp_path)))
    await app_ctx.plugin(LocalArtifactPlugin(), tmp_path / 'artifacts')
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='full'))

    async def fake_dns(host: str, port: int) -> tuple[str, ...]:
        if host == 'evil-rebind.example':
            return ('192.168.1.50',)
        if host == 'public.example':
            return ('93.184.216.34',)
        return ('93.184.216.34',)

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/redirect-internal':
            return httpx.Response(302, headers={'location': 'http://169.254.169.254/latest/meta-data/'})
        return httpx.Response(
            200,
            headers={'content-type': 'text/html; charset=utf-8'},
            text='<html><body><script>evil()</script><h1>Public Title</h1><p>Hello world</p></body></html>',
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler), follow_redirects=False)
    await app_ctx.plugin(
        CoreToolsPlugin(),
        CoreToolsConfig(
            http_client=client,
            dns_resolver=fake_dns,
            search_fn=lambda q, limit: [{'title': q, 'href': 'https://public.example', 'limit': limit}],
        ),
    )

    tools = app_ctx.get(TOOL_SERVICE)

    search_res = await tools.invoke('web_search', {'query': 'cordis python', 'max_results': 3}, _ctx('s1'))
    assert json.loads(str(search_res.content))[0]['title'] == 'cordis python'

    # Blocked SSRF URLs (wrapped as ToolResultBlock errors by ToolGuardLedgerPlugin)
    blocked_urls = (
        'file:///etc/passwd',
        'http://127.0.0.1:8080/admin',
        'http://localhost/health',
        'http://169.254.169.254/latest/meta-data/',
        'http://10.0.0.1/secret',
        'http://[::1]/',
        'http://[::ffff:127.0.0.1]/',
        'http://metadata.google.internal/computeMetadata/v1/',
        'https://evil-rebind.example/data',
        'https://public.example/redirect-internal',
    )
    for idx, bad_url in enumerate(blocked_urls):
        res = await tools.invoke('web_fetch', {'url': bad_url}, _ctx(f'ssrf-{idx}'))
        assert res.is_error is True, f'Expected SSRF block for {bad_url}'
        assert SsrfBlockedError.__name__ in str(res.content)

    # Valid public URL succeeds and strips <script>
    ok = await tools.invoke('web_fetch', {'url': 'https://public.example/article'}, _ctx('ok1'))
    assert ok.is_error is False
    parsed = json.loads(str(ok.content))
    assert 'Public Title' in parsed['text']
    assert 'evil()' not in parsed['text']
    await client.aclose()


async def test_prompt_assembler_discovery_priority_and_pre_step_hook(app_ctx: Context, tmp_path: Path) -> None:
    (tmp_path / 'AGENTS.md').write_text('Always check braces like {"a": 1} safely.', encoding='utf-8')
    (tmp_path / 'CLAUDE.md').write_text('Prefer concise diffs.', encoding='utf-8')

    await app_ctx.plugin(LocalHostExecutionPlugin(), LocalHostConfig(mode='workspace-write', root=str(tmp_path)))
    await app_ctx.plugin(PromptAssemblerPlugin(), PromptAssemblerConfig(include_workspace_rules=True))

    prompt_svc = app_ctx.get(PROMPT_SERVICE)
    sections = prompt_svc.list_sections()
    assert [s.section_id for s in sections] == ['base_identity', 'workspace_instructions', 'mode_guidance']

    disposer = prompt_svc.register_section(
        PromptSection(section_id='custom_rule', title='Custom', content='Model={{model}}', priority=20)
    )
    assembly = prompt_svc.assemble({'execution_mode': 'workspace-write', 'model': 'gpt-5'})
    assert [s.section_id for s in assembly.sections] == [
        'base_identity',
        'custom_rule',
        'workspace_instructions',
        'mode_guidance',
    ]
    assert 'Always check braces like {"a": 1} safely.' in assembly.system_prompt
    assert 'Prefer concise diffs.' in assembly.system_prompt
    assert 'Model=gpt-5' in assembly.system_prompt
    assert 'Execution mode: workspace-write.' in assembly.system_prompt
    disposer()

    # Verify agent/pre-step waterfall runs PromptAssemblerPlugin (-100) BEFORE compaction (100)
    order: list[str] = []

    async def fake_compactor(payload: dict[str, Any], nxt: Any) -> dict[str, Any]:
        order.append('compactor')
        assert payload['system_prompt'] != ''
        assert payload['messages'][0].role == 'system'
        assert payload['messages'][0].metadata.get('source') == 'prompt_assembler'
        return await nxt(payload)

    app_ctx.events.on('agent/pre-step', fake_compactor, priority=100)

    initial_payload: dict[str, Any] = {
        'run_id': 'run-1',
        'session_id': 'sess-1',
        'owner_id': 'user-bob',
        'step': 1,
        'model': 'claude-test',
        'messages': [ChatMessage(role='user', content='Hello')],
        'tools': [],
        'system_prompt': '',
        'prompt_variables': {},
        'policy': ExecutionPolicy(mode='workspace-write', root=str(tmp_path)),
        'budget_chars': 95_000,
        'metadata': {},
    }
    final_payload = await app_ctx.events.waterfall('agent/pre-step', initial_payload, lambda p: p)
    assert order == ['compactor']
    assert len(final_payload['messages']) == 2
    assert final_payload['messages'][1].content == 'Hello'
