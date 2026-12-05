"""Unit and integration tests for harness CLI commands and streaming ANSI REPL."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from harness.bootstrap import HarnessApp, build_default_registry
from harness.cli.main import cli_entry
from harness.cli.repl.ansi import format_colored_diff
from harness.cli.repl.approvals import build_edit_file_diff_preview
from harness.cli.repl.session import ReplSession
from harness.config.loader import resolve_4_layers, resolve_config
from harness.config.schema import PatchLayer, PluginEntry, ProfileSpec
from harness.kernel.context import Context
from harness.kernel.service import ServiceKey
from harness.plugins.models import count_content_tokens, deterministic_dumps
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.types import ChatMessage, ToolCallBlock


class _ScriptedModelService(ModelService):
    def __init__(self, scripts: list[list[ModelStreamChunk]], *, delay_s: float = 0.0) -> None:
        self._scripts = list(scripts)
        self._delay_s = delay_s
        self.requests: list[ModelRequest] = []

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        body = deterministic_dumps(
            {
                'model': request.model,
                'messages': [{'role': m.role, 'content': str(m.content)} for m in request.messages],
                'tools': list(request.tools),
            }
        )
        return SerializedRequest(
            body_json=body,
            char_count=len(body),
            byte_count=len(body.encode('utf-8')),
            estimated_tokens=count_content_tokens(body, model=request.model),
        )

    def count_tokens(self, content: str | Sequence[ChatMessage], *, model: str | None = None) -> int:
        return count_content_tokens(content, model=model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        self.requests.append(request)
        script = self._scripts.pop(0) if self._scripts else [
            ModelStreamChunk(delta_text='ok', finish_reason='stop', usage=ModelUsage(1, 1, 2))
        ]
        for chunk in script:
            await asyncio.sleep(self._delay_s)
            yield chunk


class _ScriptedModelPlugin:
    name: str = 'scripted-model'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    def __init__(self, service: ModelService) -> None:
        self._service = service

    async def apply(self, ctx: Context, config: Any = None) -> None:
        ctx.provide(MODEL_SERVICE, self._service)


def _make_cli_builder(
    tmp_path: Path,
    scripts: list[list[ModelStreamChunk]],
    *,
    db_path: Path | None = None,
    delay_s: float = 0.0,
) -> tuple[Any, _ScriptedModelService]:
    model_svc = _ScriptedModelService(scripts, delay_s=delay_s)
    sqlite_target = str(db_path) if db_path is not None else str(tmp_path / 'cli_state.db')

    def _builder(
        *,
        profile: str = 'local_coding',
        workspace: str | None = None,
        model: str | None = None,
    ) -> HarnessApp:
        ws = Path(workspace) if workspace else tmp_path
        registry = build_default_registry(extra_plugins={'test.model': lambda: _ScriptedModelPlugin(model_svc)})
        base = resolve_4_layers(profile=profile)
        overrides = [
            PluginEntry(entry_id='storage', plugin='harness.storage_sqlite', config={'db_path': sqlite_target}),
            PluginEntry(
                entry_id='artifacts',
                plugin='harness.artifacts_local',
                config={'root_dir': str(ws / '.harness' / 'artifacts')},
            ),
            PluginEntry(
                entry_id='execution',
                plugin='harness.execution_local',
                config={'mode': base.execution_mode, 'root': str(ws)},
            ),
            PluginEntry(entry_id='model', plugin='test.model', config={}),
        ]
        if model:
            overrides.append(
                PluginEntry(entry_id='agent_loop', plugin='harness.agent_loop', config={'default_model': model})
            )
        base_spec = ProfileSpec(
            name=base.profile_name,
            execution_mode=base.execution_mode,
            allow_code_plugins=base.allow_code_plugins,
            plugins=list(base.plugins),
            settings=dict(base.settings),
        )
        final = resolve_config([base_spec, PatchLayer(layer='runtime_overlay', name='cli-test', plugins=overrides)])
        return HarnessApp(final, registry=registry)

    return _builder, model_svc


def test_cli_headless_text_json_and_ollama_rejection(tmp_path: Path) -> None:
    builder, model_svc = _make_cli_builder(
        tmp_path,
        [
            [
                ModelStreamChunk(delta_text='Hello '),
                ModelStreamChunk(delta_text='CLI', finish_reason='stop', usage=ModelUsage(2, 2, 4)),
            ],
            [
                ModelStreamChunk(delta_thinking='plan'),
                ModelStreamChunk(delta_text='JSON ok', finish_reason='stop', usage=ModelUsage(2, 2, 4)),
            ],
        ],
    )

    out1 = io.StringIO()
    err1 = io.StringIO()
    rc1 = cli_entry(
        ['-p', 'hi', '--workspace', str(tmp_path), '--model', 'gpt-4o'],
        app_builder=builder,
        out=out1,
        err=err1,
    )
    assert rc1 == 0
    assert out1.getvalue().strip() == 'Hello CLI'
    assert model_svc.requests[0].model == 'gpt-4o'

    out2 = io.StringIO()
    err2 = io.StringIO()
    rc2 = cli_entry(['-p', 'hi json', '--json'], app_builder=builder, out=out2, err=err2)
    assert rc2 == 0
    summary = json.loads(out2.getvalue())
    assert summary['status'] == 'completed'
    assert summary['text'] == 'JSON ok'
    assert summary['thinking'] == 'plan'
    assert len(summary['events']) >= 3

    # Ollama models must be rejected
    out3 = io.StringIO()
    err3 = io.StringIO()
    rc3 = cli_entry(['-p', 'bad', '--model', 'ollama/llama3'], app_builder=builder, out=out3, err=err3)
    assert rc3 == 1
    assert 'ollama' in err3.getvalue().lower()


def test_cli_headless_pause_returns_exit_code_2(tmp_path: Path) -> None:
    builder, _ = _make_cli_builder(
        tmp_path,
        [
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c-write',
                        name='write_file',
                        arguments={'path': 'a.txt', 'content': 'blocked'},
                    )
                )
            ]
        ],
    )
    out = io.StringIO()
    err = io.StringIO()
    rc = cli_entry(['-p', 'write', '--json'], app_builder=builder, out=out, err=err)
    assert rc == 2
    assert json.loads(out.getvalue())['status'] == 'waiting_approval'


def test_cli_serve_plugins_and_sessions_commands(tmp_path: Path) -> None:
    db_file = tmp_path / 'shared.db'
    builder, _ = _make_cli_builder(
        tmp_path,
        [[ModelStreamChunk(delta_text='saved', finish_reason='stop', usage=ModelUsage(1, 1, 2))]],
        db_path=db_file,
    )

    # 1. Run a headless prompt to persist a session
    out_run = io.StringIO()
    rc = cli_entry(
        ['--resume', 'sess-cli-1', '-p', 'persist me'],
        app_builder=builder,
        out=out_run,
        err=io.StringIO(),
    )
    assert rc == 0

    # 2. sessions list
    out_sess = io.StringIO()
    rc_sess = cli_entry(['sessions', 'list', '--json'], app_builder=builder, out=out_sess, err=io.StringIO())
    assert rc_sess == 0
    sessions_data = json.loads(out_sess.getvalue())['sessions']
    assert any(s['session_id'] == 'sess-cli-1' for s in sessions_data)

    # 3. sessions resume <id> enters REPL and exits cleanly
    inputs = iter(['/status', '/exit'])
    out_res = io.StringIO()
    rc_res = cli_entry(
        ['sessions', 'resume', 'sess-cli-1'],
        app_builder=builder,
        input_fn=lambda _p: next(inputs),
        out=out_res,
        err=io.StringIO(),
    )
    assert rc_res == 0
    assert 'session=sess-cli-1' in out_res.getvalue()

    # 4. plugins list / reload
    out_plug = io.StringIO()
    assert cli_entry(['plugins', 'list', '--json'], app_builder=builder, out=out_plug, err=io.StringIO()) == 0
    assert len(json.loads(out_plug.getvalue())['plugins']) >= 5

    out_rel = io.StringIO()
    assert cli_entry(['plugins', 'reload'], app_builder=builder, out=out_rel, err=io.StringIO()) == 0
    assert 'Reloaded plugins' in out_rel.getvalue()

    # 5. serve command constructs FastAPI app and calls runner
    captured: list[tuple[Any, str, int]] = []
    rc_srv = cli_entry(
        ['serve', '--host', '127.0.0.1', '--port', '8765', '--profile', 'local_readonly'],
        app_builder=builder,
        serve_runner=lambda app, host, port: captured.append((app, host, port)),
        out=io.StringIO(),
        err=io.StringIO(),
    )
    assert rc_srv == 0
    assert len(captured) == 1
    assert captured[0][1:] == ('127.0.0.1', 8765)
    assert captured[0][0].state.harness_app.resolved.profile_name == 'local_readonly'


async def test_repl_diff_preview_approvals_always_deny_and_ask_user(tmp_path: Path) -> None:
    target = tmp_path / 'sample.py'
    target.write_text('x = 1\ny = 2\n', encoding='utf-8')

    builder, _ = _make_cli_builder(
        tmp_path,
        [
            # Turn 1: edit_file -> user answers 'a' (always) -> second edit_file runs without prompting!
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='e1',
                        name='edit_file',
                        arguments={'path': 'sample.py', 'old_text': 'x = 1', 'new_text': 'x = 10'},
                    )
                )
            ],
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='e2',
                        name='edit_file',
                        arguments={'path': 'sample.py', 'old_text': 'y = 2', 'new_text': 'y = 20'},
                    )
                )
            ],
            [ModelStreamChunk(delta_text='both edits applied', finish_reason='stop', usage=ModelUsage(2, 2, 4))],
            # Turn 2: ask_user with options -> user picks '2' -> resumes with 'blue'
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='a1',
                        name='ask_user',
                        arguments={'question': 'Pick one', 'options': ['red', 'blue']},
                    )
                )
            ],
            [ModelStreamChunk(delta_text='chose blue', finish_reason='stop', usage=ModelUsage(2, 2, 4))],
        ],
    )
    app = builder(workspace=str(tmp_path))
    prompts_seen: list[str] = []
    scripted_inputs = iter(['edit sample', 'a', 'ask me', '2', '/exit'])

    def _fake_input(prompt_text: str) -> str:
        prompts_seen.append(prompt_text)
        return next(scripted_inputs)

    out = io.StringIO()
    err = io.StringIO()
    async with app:
        repl = ReplSession(
            app,
            workspace=tmp_path,
            input_fn=_fake_input,
            out=out,
            err=err,
            use_color=True,
        )
        rc = await repl.run_loop()

    assert rc == 0
    rendered = out.getvalue()
    assert target.read_text(encoding='utf-8') == 'x = 10\ny = 20\n'
    # Unified diff preview was colored and displayed on first edit_file prompt
    assert '\x1b[31m-x = 1' in rendered
    assert '\x1b[32m+x = 10' in rendered
    assert 'both edits applied' in rendered
    assert 'chose blue' in rendered
    # Only ONE approval prompt occurred for edit_file because 'a' updated always-allow policy
    approval_prompts = [p for p in prompts_seen if '[y]es' in p]
    assert len(approval_prompts) == 1

    # Also verify direct APPROVAL_SERVICE integration for [d]eny
    deny_inputs = iter(['d'])
    async with builder(workspace=str(tmp_path)) as app2:
        repl2 = ReplSession(
            app2,
            workspace=tmp_path,
            input_fn=lambda _p: next(deny_inputs),
            out=io.StringIO(),
            err=io.StringIO(),
            use_color=False,
        )
        approval_svc = app2.ctx.get(APPROVAL_SERVICE)
        approval_svc.update_policy(
            mode='ask',
            allow_patterns=(),
            ask_patterns=(),
            deny_patterns=(),
            approval_handler=repl2.approval.make_approval_handler(),
        )
        res = await approval_svc.request_approval(
            ApprovalRequest(
                request_id='req-1',
                run_id='r-1',
                session_id='s-1',
                owner_id='local-user',
                action='run_shell',
                tool_name='run_shell',
                arguments={'command': 'echo hi'},
            )
        )
        assert res.approved is False
        assert 'run_shell' in repl2.approval.always_denied_tools


async def test_repl_slash_commands_and_ctrl_c_cancellation(tmp_path: Path) -> None:
    builder, _ = _make_cli_builder(
        tmp_path,
        [
            [ModelStreamChunk(delta_text='t1', finish_reason='stop', usage=ModelUsage(1, 1, 2))],
            [ModelStreamChunk(delta_text='t2', finish_reason='stop', usage=ModelUsage(1, 1, 2))],
            [
                ModelStreamChunk(delta_text='slow1'),
                ModelStreamChunk(delta_text='slow2'),
                ModelStreamChunk(delta_text='slow3', finish_reason='stop', usage=ModelUsage(1, 1, 2)),
            ],
        ],
        delay_s=0.03,
    )
    app = builder(workspace=str(tmp_path))
    out = io.StringIO()
    err = io.StringIO()

    async with app:
        repl = ReplSession(
            app,
            workspace=tmp_path,
            input_fn=lambda _p: '/exit',
            out=out,
            err=err,
            use_color=False,
        )
        await repl.ensure_session()

        # Slash commands
        assert await repl.handle_slash_command('/help') is True
        assert await repl.handle_slash_command('/plan') is True
        assert repl.phase == 'plan'
        assert await repl.handle_slash_command('/execute') is True
        assert repl.phase == 'execute'
        assert await repl.handle_slash_command('/model gpt-4o-mini') is True
        assert await repl.handle_slash_command('/plugins') is True

        # Build two turns and test /compact
        await repl.run_turn('turn one')
        await repl.run_turn('turn two')
        before_len = len(repl.history)
        await repl.handle_slash_command('/compact')
        assert len(repl.history) < before_len

        await repl.handle_slash_command('/status')
        await repl.handle_slash_command('/resume')
        assert await repl.handle_slash_command('/exit') is False

        # Simulate Ctrl+C (KeyboardInterrupt) during an active streaming run
        orig_stream = repl._stream_until_pause_or_done

        async def _interrupting_stream(run_id: str, after_sequence: int, text_chunks: list[str]) -> int:
            raise KeyboardInterrupt()

        repl._stream_until_pause_or_done = _interrupting_stream  # type: ignore[method-assign]
        cancelled_status = await repl.run_turn('interrupt me')
        repl._stream_until_pause_or_done = orig_stream  # type: ignore[method-assign]

        assert cancelled_status is not None
        assert cancelled_status.status == 'cancelled'
        assert '[Cancelled run' in out.getvalue()

        # Verify storage also persisted cancelled status
        storage = app.ctx.get(STORAGE_SERVICE)
        persisted = await storage.get_run_status(cancelled_status.run_id, owner_id=repl.owner_id)
        assert persisted is not None
        assert persisted.status == 'cancelled'


def test_diff_preview_formatting_helpers(tmp_path: Path) -> None:
    f = tmp_path / 'demo.txt'
    f.write_text('alpha\nbeta\ngamma\n', encoding='utf-8')
    diff = build_edit_file_diff_preview(
        {'path': 'demo.txt', 'old_text': 'beta', 'new_text': 'BETA'},
        workspace_root=tmp_path,
    )
    assert '-beta' in diff
    assert '+BETA' in diff
    colored = format_colored_diff(diff, use_color=True)
    assert '\x1b[32m+BETA' in colored
    assert '\x1b[31m-beta' in colored
    assert format_colored_diff(diff, use_color=False) == diff
