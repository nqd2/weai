"""CLI entrypoint for mini-hermes-harness (REPL, headless -p, serve, plugins, sessions)."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from harness.bootstrap import HarnessApp
from harness.cli.repl.approvals import InputFn
from harness.cli.repl.session import ReplSession
from harness.config.loader import resolve_4_layers, resolve_config
from harness.config.registry import ConfigRegistry
from harness.config.schema import PatchLayer, PluginEntry, ProfileSpec, ResolvedConfig
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.plugins.models import assert_not_ollama
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, StartRunRequest
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.types import ChatMessage, ConversationEngineBinding, EventPage, RunBinding, TurnEvent
from harness.server.config_builder import is_model_provider_entry

AppBuilderFn = Callable[..., HarnessApp]
ServeRunnerFn = Callable[[Any, str, int], None]


def _choose_model_entry(model: str | None) -> PluginEntry:
    anthropic_key = os.environ.get('ANTHROPIC_API_KEY', '')
    openai_key = os.environ.get('OPENAI_API_KEY', '')
    use_anthropic = bool(
        (model and model.lower().startswith('claude'))
        or (not model and anthropic_key and not openai_key)
    )
    if use_anthropic:
        return PluginEntry(
            entry_id='model',
            plugin='harness.model_anthropic',
            enabled=True,
            config={
                'api_key': anthropic_key,
                'default_model': model or 'claude-sonnet-4-20250514',
            },
        )
    return PluginEntry(
        entry_id='model',
        plugin='harness.model_openai',
        enabled=True,
        config={
            'api_key': openai_key,
            'base_url': os.environ.get('OPENAI_BASE_URL') or None,
            'default_model': model or 'gpt-4o-mini',
        },
    )


def _build_workspace_overrides(base: ResolvedConfig, workspace: Path) -> list[PluginEntry]:
    ws_root = workspace.resolve()
    overrides: list[PluginEntry] = []

    exec_entry = base.get_entry('execution')
    if exec_entry is not None and exec_entry.enabled:
        cfg = dict(exec_entry.config)
        cfg['root'] = str(ws_root)
        overrides.append(PluginEntry(entry_id='execution', plugin=exec_entry.plugin, enabled=True, config=cfg))

    storage_entry = base.get_entry('storage')
    if storage_entry is not None and storage_entry.enabled and storage_entry.plugin == 'harness.storage_sqlite':
        db_raw = str(storage_entry.config.get('db_path', '.harness/state.db'))
        if db_raw != ':memory:' and not Path(db_raw).is_absolute():
            cfg = dict(storage_entry.config)
            cfg['db_path'] = str(ws_root / db_raw)
            overrides.append(PluginEntry(entry_id='storage', plugin=storage_entry.plugin, enabled=True, config=cfg))

    art_entry = base.get_entry('artifacts')
    if art_entry is not None and art_entry.enabled and art_entry.plugin == 'harness.artifacts_local':
        art_raw = str(art_entry.config.get('root_dir', '.harness/artifacts'))
        if not Path(art_raw).is_absolute():
            cfg = dict(art_entry.config)
            cfg['root_dir'] = str(ws_root / art_raw)
            overrides.append(PluginEntry(entry_id='artifacts', plugin=art_entry.plugin, enabled=True, config=cfg))

    return overrides


def build_cli_harness_app(
    *,
    profile: str = 'local_coding',
    workspace: str | Path | None = None,
    model: str | None = None,
    registry: ConfigRegistry | None = None,
) -> HarnessApp:
    """Resolve layered config with CLI workspace/model overrides and construct HarnessApp."""
    if model:
        assert_not_ollama(model=model)
    base = resolve_4_layers(profile=profile)
    overrides: list[PluginEntry] = []
    if workspace is not None:
        overrides.extend(_build_workspace_overrides(base, Path(workspace)))
    if model:
        loop_entry = base.get_entry('agent_loop')
        if loop_entry is not None and loop_entry.enabled:
            cfg = dict(loop_entry.config)
            cfg['default_model'] = model
            overrides.append(PluginEntry(entry_id='agent_loop', plugin=loop_entry.plugin, enabled=True, config=cfg))

    has_model = any(is_model_provider_entry(entry, registry) for entry in base.plugins)
    if not has_model:
        overrides.append(_choose_model_entry(model))

    if not overrides:
        return HarnessApp(base, registry=registry)

    base_spec = ProfileSpec(
        name=base.profile_name,
        execution_mode=base.execution_mode,
        allow_code_plugins=base.allow_code_plugins,
        plugins=list(base.plugins),
        settings=dict(base.settings),
    )
    overlay = PatchLayer(layer='runtime_overlay', name='cli-runtime', plugins=overrides)
    final = resolve_config([base_spec, overlay])
    return HarnessApp(final, registry=registry)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='harness', description='Mini-Hermes Harness CLI')
    parser.add_argument('--profile', default='local_coding', help='Config profile name or path (default: local_coding)')
    parser.add_argument('--workspace', default=None, help='Workspace root directory')
    parser.add_argument('--model', default=None, help='Model name override (Ollama is disallowed)')
    parser.add_argument('--resume', default=None, metavar='SESSION_ID', help='Resume an existing session in REPL')
    parser.add_argument('--owner', default='local-user', help='Owner principal id (default: local-user)')
    parser.add_argument('--no-color', action='store_true', help='Disable ANSI color output')
    parser.add_argument('-p', '--prompt', default=None, help='Headless single-shot prompt')
    parser.add_argument('--json', action='store_true', dest='json_output', help='Emit JSON output')

    subparsers = parser.add_subparsers(dest='command')

    serve_p = subparsers.add_parser('serve', help='Launch local FastAPI/Uvicorn runtime server')
    serve_p.add_argument('--host', default='127.0.0.1', help='Bind host (default: 127.0.0.1)')
    serve_p.add_argument('--port', type=int, default=8765, help='Bind port (default: 8765)')
    serve_p.add_argument('--profile', default=argparse.SUPPRESS, help='Config profile name or path')
    serve_p.add_argument('--workspace', default=argparse.SUPPRESS, help='Workspace root directory')
    serve_p.add_argument('--model', default=argparse.SUPPRESS, help='Default model name')

    plugins_p = subparsers.add_parser('plugins', help='Inspect or reload harness plugins')
    plugins_sub = plugins_p.add_subparsers(dest='plugins_action', required=True)
    p_list = plugins_sub.add_parser('list', help='List active plugins')
    p_list.add_argument('--json', action='store_true', dest='json_output', default=argparse.SUPPRESS)
    p_reload = plugins_sub.add_parser('reload', help='Reload skills and plugin configuration')
    p_reload.add_argument('--json', action='store_true', dest='json_output', default=argparse.SUPPRESS)

    sessions_p = subparsers.add_parser('sessions', help='List or resume persisted sessions')
    sessions_sub = sessions_p.add_subparsers(dest='sessions_action', required=True)
    s_list = sessions_sub.add_parser('list', help='List persisted sessions')
    s_list.add_argument('--json', action='store_true', dest='json_output', default=argparse.SUPPRESS)
    s_resume = sessions_sub.add_parser('resume', help='Resume a persisted session in REPL')
    s_resume.add_argument('session_id', help='Session ID to resume')

    return parser


def _serialize_event(event: TurnEvent) -> dict[str, Any]:
    created = event.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=dt.UTC)
    return {
        'event_id': event.event_id,
        'run_id': event.run_id,
        'session_id': event.session_id,
        'sequence': event.sequence,
        'kind': event.kind,
        'payload': dict(event.payload),
        'created_at': created.astimezone(dt.UTC).isoformat(),
    }


def _exit_code_for_status(status_name: str) -> int:
    if status_name == 'completed':
        return 0
    if status_name in ('waiting_approval', 'waiting_user_input'):
        return 2
    if status_name == 'cancelled':
        return 3
    return 1


async def _run_headless_prompt(
    app: HarnessApp,
    *,
    prompt: str,
    owner_id: str,
    session_id: str | None,
    model: str | None,
    json_output: bool,
    out: IO[str],
    err: IO[str],
) -> int:
    async with app:
        storage = app.ctx.get(STORAGE_SERVICE)
        agent_loop = app.ctx.get(AGENT_LOOP_SERVICE)
        sess_id = session_id or f'sess-{uuid.uuid4().hex[:12]}'
        run_id = f'run-{uuid.uuid4().hex[:12]}'
        await storage.create_or_get_session(
            sess_id,
            owner_id=owner_id,
            binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
        )
        binding = RunBinding(
            engine_type='harness.loop',
            engine_version='v1',
            engine_run_id=run_id,
            engine_thread_id=sess_id,
            tool_contract_version='auto',
            skill_snapshot_version='auto',
        )
        await agent_loop.start(
            StartRunRequest(
                run_id=run_id,
                session_id=sess_id,
                owner_id=owner_id,
                messages=(ChatMessage(role='user', content=prompt),),
                idempotency_key=f'headless-{run_id}',
                binding=binding,
                model=model,
            )
        )

        text_parts: list[str] = []
        thinking_parts: list[str] = []
        events: list[dict[str, Any]] = []
        async for item in agent_loop.stream(run_id, owner_id=owner_id):
            if isinstance(item, EventPage):
                for ev in item.events:
                    events.append(_serialize_event(ev))
                break
            events.append(_serialize_event(item))
            if item.kind == 'assistant/thinking_delta':
                thinking_parts.append(str(item.payload.get('delta', '')))
            elif item.kind == 'assistant/text_delta':
                delta = str(item.payload.get('delta', ''))
                text_parts.append(delta)
                if not json_output:
                    out.write(delta)
                    out.flush()

        status = await agent_loop.get_status(run_id, owner_id=owner_id)
        status_name = status.status if status is not None else 'failed'
        error_text = status.error if status is not None else 'Run status missing'
        full_text = ''.join(text_parts)

        if json_output:
            summary = {
                'run_id': run_id,
                'session_id': sess_id,
                'status': status_name,
                'text': full_text,
                'thinking': ''.join(thinking_parts),
                'latest_sequence': status.latest_sequence if status is not None else 0,
                'error': error_text,
                'events': events,
            }
            out.write(f'{json.dumps(summary, ensure_ascii=False, default=str)}\n')
            out.flush()
        else:
            if full_text and not full_text.endswith('\n'):
                out.write('\n')
                out.flush()
            if status_name in ('failed', 'quarantined', 'waiting_approval', 'waiting_user_input'):
                err.write(f'Run {run_id} ended with status={status_name}: {error_text or "paused/failed"}\n')
                err.flush()

        return _exit_code_for_status(status_name)


def _describe_plugins(app: HarnessApp, owner_id: str) -> list[dict[str, Any]]:
    creator = app.ctx.try_get(CREATOR_MODE_SERVICE)
    if creator is not None:
        return creator.list_active_plugins(owner_id=owner_id)
    return [
        {
            'entry_id': entry_id,
            'name': fork.name,
            'plugin_name': getattr(fork.plugin, 'name', type(fork.plugin).__name__),
            'plugin_class': type(fork.plugin).__name__,
            'active': fork.active,
            'disposed': fork.disposed,
        }
        for entry_id, fork in app.mounted.items()
    ]


async def _run_plugins_command(
    app: HarnessApp,
    *,
    action: str,
    owner_id: str,
    json_output: bool,
    out: IO[str],
) -> int:
    async with app:
        skills_reloaded = False
        if action == 'reload':
            skill_service = app.ctx.try_get(SKILL_SERVICE)
            if skill_service is not None and hasattr(skill_service, 'reload'):
                await skill_service.reload()
                skills_reloaded = True
        plugins = _describe_plugins(app, owner_id)
        if json_output:
            payload = {
                'action': action,
                'reloaded': action == 'reload',
                'skills_reloaded': skills_reloaded,
                'profile': app.resolved.profile_name,
                'plugins': plugins,
            }
            out.write(f'{json.dumps(payload, ensure_ascii=False, default=str)}\n')
        else:
            if action == 'reload':
                out.write(
                    f'Reloaded plugins (skills_reloaded={skills_reloaded}) '
                    f'for profile {app.resolved.profile_name}:\n'
                )
            else:
                out.write(f'Active plugins for profile {app.resolved.profile_name}:\n')
            for item in plugins:
                out.write(f"  - {item['entry_id']}: {item['plugin_class']} (active={item['active']})\n")
        out.flush()
    return 0


async def _run_sessions_list(
    app: HarnessApp,
    *,
    owner_id: str,
    json_output: bool,
    out: IO[str],
) -> int:
    async with app:
        storage = app.ctx.get(STORAGE_SERVICE)
        sessions = list(await storage.list_sessions(owner_id=owner_id))
        if json_output:
            payload = {
                'sessions': [
                    {
                        'session_id': s.session_id,
                        'owner_id': s.owner_id,
                        'engine_type': s.binding.engine_type,
                        'engine_version': s.binding.engine_version,
                        'created_at': s.created_at.isoformat(),
                    }
                    for s in sessions
                ]
            }
            out.write(f'{json.dumps(payload, ensure_ascii=False)}\n')
        elif not sessions:
            out.write('No sessions found.\n')
        else:
            for s in sessions:
                out.write(f'{s.session_id}\t{s.binding.engine_type}:{s.binding.engine_version}\t{s.created_at.isoformat()}\n')
        out.flush()
    return 0


async def _run_repl_command(
    app: HarnessApp,
    *,
    owner_id: str,
    session_id: str | None,
    model: str | None,
    workspace: Path | None,
    input_fn: InputFn | None,
    out: IO[str],
    err: IO[str],
    use_color: bool | None,
) -> int:
    async with app:
        repl = ReplSession(
            app,
            owner_id=owner_id,
            session_id=session_id,
            model=model,
            workspace=workspace,
            input_fn=input_fn,
            out=out,
            err=err,
            use_color=use_color,
        )
        return await repl.run_loop()


def _default_serve_runner(fastapi_app: Any, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(fastapi_app, host=host, port=port)


def _run_serve_command(
    args: argparse.Namespace,
    *,
    app_builder: AppBuilderFn | None,
    serve_runner: ServeRunnerFn | None,
) -> int:
    from harness.server.app import create_app

    harness_app = (
        app_builder(profile=args.profile, workspace=args.workspace, model=args.model)
        if app_builder is not None
        else None
    )
    fastapi_app = create_app(
        app=harness_app,
        profile=args.profile,
        workspace=args.workspace,
        default_owner_id=args.owner,
        default_model=args.model,
    )
    runner = serve_runner or _default_serve_runner
    runner(fastapi_app, args.host, args.port)
    return 0


def _dispatch_parsed(
    args: argparse.Namespace,
    *,
    app_builder: AppBuilderFn,
    serve_runner: ServeRunnerFn | None,
    input_fn: InputFn | None,
    out: IO[str],
    err: IO[str],
) -> int:
    if getattr(args, 'model', None):
        assert_not_ollama(model=args.model)

    if args.command == 'serve':
        custom_builder = None if app_builder is build_cli_harness_app else app_builder
        return _run_serve_command(args, app_builder=custom_builder, serve_runner=serve_runner)

    harness_app = app_builder(
        profile=args.profile,
        workspace=args.workspace,
        model=args.model,
    )
    ws_path = Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()
    use_color = False if args.no_color else None

    if args.command == 'plugins':
        return asyncio.run(
            _run_plugins_command(
                harness_app,
                action=args.plugins_action,
                owner_id=args.owner,
                json_output=bool(args.json_output),
                out=out,
            )
        )

    if args.command == 'sessions':
        if args.sessions_action == 'list':
            return asyncio.run(
                _run_sessions_list(
                    harness_app,
                    owner_id=args.owner,
                    json_output=bool(args.json_output),
                    out=out,
                )
            )
        return asyncio.run(
            _run_repl_command(
                harness_app,
                owner_id=args.owner,
                session_id=args.session_id,
                model=args.model,
                workspace=ws_path,
                input_fn=input_fn,
                out=out,
                err=err,
                use_color=use_color,
            )
        )

    if args.prompt is not None:
        return asyncio.run(
            _run_headless_prompt(
                harness_app,
                prompt=args.prompt,
                owner_id=args.owner,
                session_id=args.resume,
                model=args.model,
                json_output=bool(args.json_output),
                out=out,
                err=err,
            )
        )

    return asyncio.run(
        _run_repl_command(
            harness_app,
            owner_id=args.owner,
            session_id=args.resume,
            model=args.model,
            workspace=ws_path,
            input_fn=input_fn,
            out=out,
            err=err,
            use_color=use_color,
        )
    )


def cli_entry(
    argv: list[str] | None = None,
    *,
    app_builder: AppBuilderFn | None = None,
    serve_runner: ServeRunnerFn | None = None,
    input_fn: InputFn | None = None,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
) -> int:
    """Entry point for the `harness` console script."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    builder = app_builder or build_cli_harness_app
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    try:
        return _dispatch_parsed(
            args,
            app_builder=builder,
            serve_runner=serve_runner,
            input_fn=input_fn,
            out=stdout,
            err=stderr,
        )
    except ValueError as exc:
        stderr.write(f'Error: {exc}\n')
        stderr.flush()
        return 1


if __name__ == '__main__':  # pragma: no cover
    raise SystemExit(cli_entry())
