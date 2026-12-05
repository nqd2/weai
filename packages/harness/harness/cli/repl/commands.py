from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from harness.cli.repl.ansi import ANSI_BLUE, ANSI_YELLOW, _style
from harness.plugins.budget_compaction import HARD_MAX_PREP_CHARS, HARD_MAX_WIRE_BYTES, compact_complete_older_turns
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.plugins.models import assert_not_ollama
from harness.plugins.tool_guard.policy import GuardedApprovalService
from harness.seams.approval import APPROVAL_SERVICE
from harness.seams.model import MODEL_SERVICE
from harness.seams.plan import PLAN_SERVICE, ExecutionPhase
from harness.seams.skills import SKILL_SERVICE
from harness.seams.tools import TOOL_SERVICE
from harness.seams.types import RunStatus

if TYPE_CHECKING:
    from harness.cli.repl.session import ReplSession


_HELP_TEXT = """Available commands:
  /plan              Switch execution phase to plan mode (blocks workspace mutations)
  /execute           Switch execution phase to execute mode
  /compact           Compact complete older conversation turns to free budget
  /plugins [reload]  List mounted plugins and skills, or reload skills
  /resume [id]       List sessions or switch active session to <id>
  /model [name]      Show or switch the active model (Ollama disallowed)
  /status            Show session, phase, model, and latest run status
  /cancel            Cancel the active or paused run
  /help              Show this command reference
  /exit              Exit the REPL"""


async def _set_phase(session: ReplSession, phase: ExecutionPhase) -> None:
    session.phase = phase
    plan_service = session.app.ctx.try_get(PLAN_SERVICE)
    if plan_service is not None:
        target_run = session.active_run_id or session.last_run_id or f'session:{session.session_id}'
        if hasattr(plan_service, 'set_phase'):
            sig = inspect.signature(plan_service.set_phase)
            kwargs: dict[str, Any] = {'owner_id': session.owner_id, 'phase': phase}
            if 'session_id' in sig.parameters:
                kwargs['session_id'] = session.session_id
            await plan_service.set_phase(target_run, **kwargs)

    approval_service = session.app.ctx.try_get(APPROVAL_SERVICE)
    if isinstance(approval_service, GuardedApprovalService):
        current_mode = approval_service.config.mode
        if phase == 'plan':
            if session._saved_guard_mode is None:
                session._saved_guard_mode = current_mode
            approval_service.set_permission_mode('plan')
        elif session._saved_guard_mode is not None:
            approval_service.set_permission_mode(session._saved_guard_mode)
            session._saved_guard_mode = None
        elif current_mode == 'plan':
            approval_service.set_permission_mode('ask')
    session._write(_style(f'[phase -> {phase}]\n', ANSI_BLUE, use_color=session._use_color))


async def _cmd_compact(session: ReplSession) -> None:
    if not session.history:
        session._write('Nothing to compact (conversation history is empty).\n')
        return
    model_service = session.app.ctx.try_get(MODEL_SERVICE)
    tool_service = session.app.ctx.try_get(TOOL_SERVICE)
    tools = (
        [{'name': d.name, 'description': d.description, 'parameters': dict(d.parameters_schema)}
         for d in tool_service.list_schemas()]
        if tool_service is not None
        else []
    )
    compacted, dropped, _ = compact_complete_older_turns(
        session.history,
        tools=tools,
        model=session.model,
        model_service=model_service,
        char_limit=HARD_MAX_PREP_CHARS,
        byte_limit=HARD_MAX_WIRE_BYTES,
        token_limit=120_000,
        proactive_ratio=0.75,
        force_one=True,
    )
    if not dropped:
        session._write('No complete older turns available to compact.\n')
        return
    session.history = compacted
    session._write(_style(f'[compacted {len(dropped)} older turn(s)]\n', ANSI_BLUE, use_color=session._use_color))


async def _cmd_plugins(session: ReplSession, arg: str) -> None:
    if arg.strip() == 'reload':
        skill_service = session.app.ctx.try_get(SKILL_SERVICE)
        reloaded = False
        if skill_service is not None and hasattr(skill_service, 'reload'):
            await skill_service.reload()
            reloaded = True
        session._write(f'Plugins inspected (skills_reloaded={reloaded}).\n')
        return

    creator = session.app.ctx.try_get(CREATOR_MODE_SERVICE)
    if creator is not None:
        plugins = creator.list_active_plugins(owner_id=session.owner_id)
        for item in plugins:
            session._write(f"  - {item['entry_id']}: {item['plugin_class']} (active={item['active']})\n")
        return

    for entry_id, fork in session.app.mounted.items():
        session._write(f'  - {entry_id}: {type(fork.plugin).__name__} (active={fork.active})\n')


async def _cmd_resume(session: ReplSession, arg: str) -> None:
    target = arg.strip()
    storage = session._storage()
    if not target:
        sessions = list(await storage.list_sessions(owner_id=session.owner_id))
        if not sessions:
            session._write('No persisted sessions found.\n')
            return
        for sess in sessions:
            marker = '*' if sess.session_id == session.session_id else ' '
            session._write(f' {marker} {sess.session_id} ({sess.binding.engine_type}:{sess.binding.engine_version})\n')
        return

    session.session_id = target
    session.history = []
    await session.ensure_session()
    session._write(_style(f'[resumed session {session.session_id}]\n', ANSI_BLUE, use_color=session._use_color))


def _cmd_model(session: ReplSession, arg: str) -> None:
    target = arg.strip()
    if not target:
        session._write(f'Current model: {session.model}\n')
        return
    assert_not_ollama(model=target)
    session.model = target
    session._write(_style(f'[model -> {session.model}]\n', ANSI_BLUE, use_color=session._use_color))


async def _cmd_status(session: ReplSession) -> None:
    run_id = session.active_run_id or session.last_run_id
    run_status: RunStatus | None = None
    if run_id is not None:
        run_status = await session._agent_loop().get_status(run_id, owner_id=session.owner_id)
    session._write(
        f'session={session.session_id} profile={session.app.resolved.profile_name} '
        f'phase={session.phase} model={session.model} history={len(session.history)}\n'
    )
    if run_status is not None:
        session._write(
            f'run={run_status.run_id} status={run_status.status} '
            f'seq={run_status.latest_sequence} cp={run_status.checkpoint_version}\n'
        )


async def _cmd_cancel(session: ReplSession) -> None:
    target = session.active_run_id or session.last_run_id
    if target is None:
        session._write('No active run to cancel.\n')
        return
    status = await session._agent_loop().cancel(target, owner_id=session.owner_id, reason='user_command')
    session._write(_style(f'[run {status.run_id}: {status.status}]\n', ANSI_YELLOW, use_color=session._use_color))


async def dispatch_slash_command(session: ReplSession, line: str) -> bool:
    """Execute a REPL slash command; return False when the REPL should exit."""
    stripped = line.strip()
    cmd, _, rest = stripped.partition(' ')
    cmd = cmd.lower()
    if cmd in ('/exit', '/quit'):
        return False
    async_handlers: dict[str, Callable[[], Awaitable[None]]] = {
        '/plan': lambda: _set_phase(session, 'plan'),
        '/execute': lambda: _set_phase(session, 'execute'),
        '/compact': lambda: _cmd_compact(session),
        '/plugins': lambda: _cmd_plugins(session, rest),
        '/resume': lambda: _cmd_resume(session, rest),
        '/status': lambda: _cmd_status(session),
        '/cancel': lambda: _cmd_cancel(session),
    }
    if cmd == '/help':
        session._write(f'{_HELP_TEXT}\n')
    elif cmd == '/model':
        _cmd_model(session, rest)
    elif cmd in async_handlers:
        await async_handlers[cmd]()
    else:
        session._write(f'Unknown command: {cmd}. Type /help for available commands.\n')
    return True
