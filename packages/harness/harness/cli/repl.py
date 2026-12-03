"""Streaming ANSI REPL UI with unified diff previews, interactive approvals, slash commands, and Ctrl+C."""

from __future__ import annotations

import asyncio
import difflib
import inspect
import os
import signal
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import IO, Any

from harness.bootstrap import HarnessApp
from harness.plugins.budget_compaction import HARD_MAX_PREP_CHARS, HARD_MAX_WIRE_BYTES, compact_complete_older_turns
from harness.plugins.creator_mode.service import CREATOR_MODE_SERVICE
from harness.plugins.models import assert_not_ollama
from harness.plugins.tool_guard_ledger import GuardedApprovalService
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest, ApprovalResolution
from harness.seams.model import MODEL_SERVICE
from harness.seams.plan import PLAN_SERVICE, ExecutionPhase
from harness.seams.skills import SKILL_SERVICE
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE
from harness.seams.types import (
    ChatMessage,
    ConversationEngineBinding,
    EventPage,
    RunBinding,
    RunStatus,
    SessionRecord,
    TextBlock,
    TurnEvent,
)

ANSI_RESET = '\x1b[0m'
ANSI_BOLD = '\x1b[1m'
ANSI_DIM = '\x1b[2m'
ANSI_ITALIC = '\x1b[3m'
ANSI_RED = '\x1b[31m'
ANSI_GREEN = '\x1b[32m'
ANSI_YELLOW = '\x1b[33m'
ANSI_BLUE = '\x1b[34m'
ANSI_MAGENTA = '\x1b[35m'
ANSI_CYAN = '\x1b[36m'

InputFn = Callable[[str], Awaitable[str] | str]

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


def _style(text: str, code: str, *, use_color: bool) -> str:
    if not use_color or not text:
        return text
    return f'{code}{text}{ANSI_RESET}'


def format_colored_diff(diff_text: str, *, use_color: bool = True) -> str:
    """Apply ANSI colors to unified diff headers, hunks, additions, and deletions."""
    if not diff_text or not use_color:
        return diff_text
    colored: list[str] = []
    for line in diff_text.splitlines(keepends=True):
        if line.startswith(('+++', '---')):
            colored.append(_style(line, ANSI_BOLD, use_color=True))
        elif line.startswith('@@'):
            colored.append(_style(line, ANSI_CYAN, use_color=True))
        elif line.startswith('+'):
            colored.append(_style(line, ANSI_GREEN, use_color=True))
        elif line.startswith('-'):
            colored.append(_style(line, ANSI_RED, use_color=True))
        else:
            colored.append(line)
    return ''.join(colored)


def _safe_resolve_workspace_file(workspace_root: Path, rel_path: str) -> Path | None:
    try:
        root_real = workspace_root.resolve()
        candidate = (root_real / rel_path).resolve()
        if not candidate.is_relative_to(root_real):
            return None
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def build_edit_file_diff_preview(
    arguments: Mapping[str, Any],
    *,
    workspace_root: Path | None = None,
) -> str:
    """Generate a unified diff preview for an edit_file tool call before execution."""
    raw_path = str(arguments.get('path') or '<unknown>')
    old_text = str(arguments.get('old_text') or '')
    new_text = str(arguments.get('new_text') or '')
    replace_all = bool(arguments.get('replace_all', False))

    if workspace_root is not None:
        target = _safe_resolve_workspace_file(workspace_root, raw_path)
        if target is not None:
            try:
                before = target.read_text(encoding='utf-8')
                if old_text and old_text in before:
                    after = before.replace(old_text, new_text) if replace_all else before.replace(old_text, new_text, 1)
                    diff = ''.join(
                        difflib.unified_diff(
                            before.splitlines(keepends=True),
                            after.splitlines(keepends=True),
                            fromfile=f'a/{raw_path}',
                            tofile=f'b/{raw_path}',
                        )
                    )
                    if diff:
                        return diff
            except OSError:
                pass

    return ''.join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f'a/{raw_path}',
            tofile=f'b/{raw_path}',
        )
    )


async def _call_input(input_fn: InputFn, prompt_text: str) -> str:
    result = input_fn(prompt_text)
    if inspect.isawaitable(result):
        return await result
    return result


async def _default_stdin_input(prompt_text: str) -> str:
    return await asyncio.to_thread(input, prompt_text)


class ReplApprovalController:
    """Interactive [y]es / [n]o / [a]lways / [d]eny approval and ask_user prompt handler."""

    def __init__(
        self,
        *,
        app: HarnessApp,
        owner_id: str,
        workspace: Path,
        input_fn: InputFn | None = None,
        out: IO[str] | None = None,
        use_color: bool = True,
    ) -> None:
        self._app = app
        self._owner_id = owner_id
        self._workspace = workspace
        self._input_fn = input_fn or _default_stdin_input
        self._out = out or sys.stdout
        self._use_color = use_color
        self.always_allowed_tools: set[str] = set()
        self.always_denied_tools: set[str] = set()

    def _write(self, text: str) -> None:
        self._out.write(text)
        self._out.flush()

    def _update_guard_policy(self, tool_name: str, *, allow: bool) -> None:
        approval_service = self._app.ctx.try_get(APPROVAL_SERVICE)
        if not isinstance(approval_service, GuardedApprovalService):
            return
        cfg = approval_service._config
        if allow:
            if tool_name not in cfg.allow_patterns:
                approval_service._config = replace(cfg, allow_patterns=(*cfg.allow_patterns, tool_name))
        elif tool_name not in cfg.deny_patterns:
            approval_service._config = replace(cfg, deny_patterns=(*cfg.deny_patterns, tool_name))

    def _render_approval_header(self, request: ApprovalRequest) -> None:
        tool_name = request.tool_name or request.action
        header = _style(f'\n[Approval Required] tool={tool_name}', ANSI_YELLOW + ANSI_BOLD, use_color=self._use_color)
        self._write(f'{header}\n')
        if request.reason:
            self._write(_style(f'  reason: {request.reason}\n', ANSI_DIM, use_color=self._use_color))
        if tool_name == 'edit_file':
            diff = build_edit_file_diff_preview(request.arguments, workspace_root=self._workspace)
            if diff:
                self._write(format_colored_diff(diff, use_color=self._use_color))
                if not diff.endswith('\n'):
                    self._write('\n')
                return
        if request.arguments:
            for key, value in request.arguments.items():
                val_text = str(value)
                if len(val_text) > 200:
                    val_text = f'{val_text[:197]}...'
                self._write(f'  {key}: {val_text}\n')

    async def prompt_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        """Prompt for [y]es / [n]o / [a]lways / [d]eny and return an ApprovalResolution."""
        tool_name = request.tool_name or request.action
        if tool_name in self.always_allowed_tools:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=True,
                approver_id=request.owner_id or self._owner_id,
                reason=f'Always allowed in session ({tool_name})',
            )
        if tool_name in self.always_denied_tools:
            return ApprovalResolution(
                request_id=request.request_id,
                approved=False,
                approver_id=request.owner_id or self._owner_id,
                reason=f'Always denied in session ({tool_name})',
            )

        self._render_approval_header(request)
        prompt = _style('[y]es / [n]o / [a]lways / [d]eny: ', ANSI_BOLD, use_color=self._use_color)
        while True:
            try:
                raw = (await _call_input(self._input_fn, prompt)).strip().lower()
            except (EOFError, KeyboardInterrupt):
                raw = 'n'
            if raw in ('y', 'yes'):
                return ApprovalResolution(
                    request_id=request.request_id,
                    approved=True,
                    approver_id=request.owner_id or self._owner_id,
                    reason='Approved by user',
                )
            if raw in ('n', 'no', ''):
                return ApprovalResolution(
                    request_id=request.request_id,
                    approved=False,
                    approver_id=request.owner_id or self._owner_id,
                    reason='Rejected by user',
                )
            if raw in ('a', 'always'):
                self.always_allowed_tools.add(tool_name)
                self._update_guard_policy(tool_name, allow=True)
                return ApprovalResolution(
                    request_id=request.request_id,
                    approved=True,
                    approver_id=request.owner_id or self._owner_id,
                    reason=f'Always allowed ({tool_name})',
                )
            if raw in ('d', 'deny'):
                self.always_denied_tools.add(tool_name)
                self._update_guard_policy(tool_name, allow=False)
                return ApprovalResolution(
                    request_id=request.request_id,
                    approved=False,
                    approver_id=request.owner_id or self._owner_id,
                    reason=f'Always denied ({tool_name})',
                )
            self._write('Please enter y, n, a, or d.\n')

    async def prompt_user_input(self, question: str, *, options: Sequence[str] = ()) -> str:
        """Prompt the interactive user for an ask_user tool call."""
        title = _style(f'\n[Input Requested] {question}', ANSI_CYAN + ANSI_BOLD, use_color=self._use_color)
        self._write(f'{title}\n')
        for idx, opt in enumerate(options, start=1):
            self._write(f'  {idx}. {opt}\n')
        prompt = _style('Answer: ', ANSI_BOLD, use_color=self._use_color)
        try:
            raw = (await _call_input(self._input_fn, prompt)).strip()
        except (EOFError, KeyboardInterrupt):
            return ''
        if options and raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(options):
                return str(options[choice - 1])
        return raw

    def make_approval_handler(self) -> Callable[[ApprovalRequest], Awaitable[ApprovalResolution]]:
        """Return an ApprovalHandler callable compatible with GuardedApprovalService."""
        return self.prompt_approval


def _supports_ansi(out: IO[str]) -> bool:
    if os.environ.get('NO_COLOR'):
        return False
    isatty = getattr(out, 'isatty', None)
    return bool(callable(isatty) and isatty())


async def _fetch_sessions(storage: StorageService, owner_id: str) -> list[SessionRecord]:
    if hasattr(storage, 'list_sessions'):
        return list(await storage.list_sessions(owner_id=owner_id))
    if hasattr(storage, '_ensure_conn') and hasattr(storage, '_fetchall'):
        conn = await storage._ensure_conn()
        rows = await storage._fetchall(
            conn,
            'SELECT * FROM sessions WHERE owner_id = ? ORDER BY created_at DESC',
            (owner_id,),
        )
        import datetime as dt
        import json

        return [
            SessionRecord(
                session_id=row['session_id'],
                owner_id=row['owner_id'],
                binding=ConversationEngineBinding(
                    engine_type=row['engine_type'],
                    engine_version=row['engine_version'],
                ),
                created_at=dt.datetime.fromisoformat(row['created_at']),
                metadata=json.loads(row['metadata_json'] or '{}'),
            )
            for row in rows
        ]
    return []


class ReplSession:
    """Interactive streaming terminal session over HarnessApp and AgentLoopService."""

    def __init__(
        self,
        app: HarnessApp,
        *,
        owner_id: str = 'local-user',
        session_id: str | None = None,
        model: str | None = None,
        workspace: Path | None = None,
        input_fn: InputFn | None = None,
        out: IO[str] | None = None,
        err: IO[str] | None = None,
        use_color: bool | None = None,
    ) -> None:
        self.app = app
        self.owner_id = owner_id
        self.session_id = session_id or f'sess-{uuid.uuid4().hex[:12]}'
        self.model = model or self._resolve_default_model()
        self.workspace = (workspace or Path.cwd()).resolve()
        self._input_fn = input_fn or _default_stdin_input
        self._out = out or sys.stdout
        self._err = err or sys.stderr
        self._use_color = _supports_ansi(self._out) if use_color is None else use_color
        self.phase: ExecutionPhase = 'execute'
        self._saved_guard_mode: Any = None
        self.history: list[ChatMessage] = []
        self.last_run_id: str | None = None
        self.active_run_id: str | None = None
        self.approval = ReplApprovalController(
            app=app,
            owner_id=owner_id,
            workspace=self.workspace,
            input_fn=self._input_fn,
            out=self._out,
            use_color=self._use_color,
        )

    def _resolve_default_model(self) -> str:
        loop_entry = self.app.resolved.get_entry('agent_loop')
        if loop_entry is not None and loop_entry.config.get('default_model'):
            return str(loop_entry.config['default_model'])
        model_entry = self.app.resolved.get_entry('model')
        if model_entry is not None and model_entry.config.get('default_model'):
            return str(model_entry.config['default_model'])
        return 'gpt-4o-mini'

    def _write(self, text: str) -> None:
        self._out.write(text)
        self._out.flush()

    def _write_err(self, text: str) -> None:
        self._err.write(text)
        self._err.flush()

    def _agent_loop(self) -> AgentLoopService:
        return self.app.ctx.get(AGENT_LOOP_SERVICE)

    def _storage(self) -> StorageService:
        return self.app.ctx.get(STORAGE_SERVICE)

    async def ensure_session(self) -> SessionRecord:
        """Ensure the current session_id exists in StorageService."""
        return await self._storage().create_or_get_session(
            self.session_id,
            owner_id=self.owner_id,
            binding=ConversationEngineBinding(engine_type='harness.loop', engine_version='v1'),
        )

    async def _set_phase(self, phase: ExecutionPhase) -> None:
        self.phase = phase
        plan_service = self.app.ctx.try_get(PLAN_SERVICE)
        if plan_service is not None:
            target_run = self.active_run_id or self.last_run_id or f'session:{self.session_id}'
            if hasattr(plan_service, 'set_phase'):
                sig = inspect.signature(plan_service.set_phase)
                kwargs: dict[str, Any] = {'owner_id': self.owner_id, 'phase': phase}
                if 'session_id' in sig.parameters:
                    kwargs['session_id'] = self.session_id
                await plan_service.set_phase(target_run, **kwargs)

        approval_service = self.app.ctx.try_get(APPROVAL_SERVICE)
        if isinstance(approval_service, GuardedApprovalService):
            cfg = approval_service._config
            if phase == 'plan':
                if self._saved_guard_mode is None:
                    self._saved_guard_mode = cfg.mode
                approval_service._config = replace(cfg, mode='plan')
            elif self._saved_guard_mode is not None:
                approval_service._config = replace(cfg, mode=self._saved_guard_mode)
                self._saved_guard_mode = None
            elif cfg.mode == 'plan':
                approval_service._config = replace(cfg, mode='ask')
        self._write(_style(f'[phase -> {phase}]\n', ANSI_BLUE, use_color=self._use_color))

    async def _cmd_compact(self) -> None:
        if not self.history:
            self._write('Nothing to compact (conversation history is empty).\n')
            return
        model_service = self.app.ctx.try_get(MODEL_SERVICE)
        tool_service = self.app.ctx.try_get(TOOL_SERVICE)
        tools = (
            [{'name': d.name, 'description': d.description, 'parameters': dict(d.parameters_schema)}
             for d in tool_service.list_schemas()]
            if tool_service is not None
            else []
        )
        compacted, dropped, _ = compact_complete_older_turns(
            self.history,
            tools=tools,
            model=self.model,
            model_service=model_service,
            char_limit=HARD_MAX_PREP_CHARS,
            byte_limit=HARD_MAX_WIRE_BYTES,
            token_limit=120_000,
            proactive_ratio=0.75,
            force_one=True,
        )
        if not dropped:
            self._write('No complete older turns available to compact.\n')
            return
        self.history = compacted
        self._write(_style(f'[compacted {len(dropped)} older turn(s)]\n', ANSI_BLUE, use_color=self._use_color))

    async def _cmd_plugins(self, arg: str) -> None:
        if arg.strip() == 'reload':
            skill_service = self.app.ctx.try_get(SKILL_SERVICE)
            reloaded = False
            if skill_service is not None and hasattr(skill_service, 'reload'):
                await skill_service.reload()
                reloaded = True
            self._write(f'Plugins inspected (skills_reloaded={reloaded}).\n')
            return

        creator = self.app.ctx.try_get(CREATOR_MODE_SERVICE)
        if creator is not None:
            plugins = creator.list_active_plugins(owner_id=self.owner_id)
            for item in plugins:
                self._write(f"  - {item['entry_id']}: {item['plugin_class']} (active={item['active']})\n")
            return

        for entry_id, fork in self.app.mounted.items():
            self._write(f'  - {entry_id}: {type(fork.plugin).__name__} (active={fork.active})\n')

    async def _cmd_resume(self, arg: str) -> None:
        target = arg.strip()
        storage = self._storage()
        if not target:
            sessions = await _fetch_sessions(storage, self.owner_id)
            if not sessions:
                self._write('No persisted sessions found.\n')
                return
            for sess in sessions:
                marker = '*' if sess.session_id == self.session_id else ' '
                self._write(f' {marker} {sess.session_id} ({sess.binding.engine_type}:{sess.binding.engine_version})\n')
            return

        self.session_id = target
        self.history = []
        await self.ensure_session()
        self._write(_style(f'[resumed session {self.session_id}]\n', ANSI_BLUE, use_color=self._use_color))

    def _cmd_model(self, arg: str) -> None:
        target = arg.strip()
        if not target:
            self._write(f'Current model: {self.model}\n')
            return
        assert_not_ollama(model=target)
        self.model = target
        self._write(_style(f'[model -> {self.model}]\n', ANSI_BLUE, use_color=self._use_color))

    async def _cmd_status(self) -> None:
        run_id = self.active_run_id or self.last_run_id
        run_status: RunStatus | None = None
        if run_id is not None:
            run_status = await self._agent_loop().get_status(run_id, owner_id=self.owner_id)
        self._write(
            f'session={self.session_id} profile={self.app.resolved.profile_name} '
            f'phase={self.phase} model={self.model} history={len(self.history)}\n'
        )
        if run_status is not None:
            self._write(
                f'run={run_status.run_id} status={run_status.status} '
                f'seq={run_status.latest_sequence} cp={run_status.checkpoint_version}\n'
            )

    async def _cmd_cancel(self) -> None:
        target = self.active_run_id or self.last_run_id
        if target is None:
            self._write('No active run to cancel.\n')
            return
        status = await self._agent_loop().cancel(target, owner_id=self.owner_id, reason='user_command')
        self._write(_style(f'[run {status.run_id}: {status.status}]\n', ANSI_YELLOW, use_color=self._use_color))

    async def handle_slash_command(self, line: str) -> bool:
        """Execute a REPL slash command; return False when the REPL should exit."""
        stripped = line.strip()
        cmd, _, rest = stripped.partition(' ')
        cmd = cmd.lower()
        if cmd in ('/exit', '/quit'):
            return False
        async_handlers: dict[str, Callable[[], Awaitable[None]]] = {
            '/plan': lambda: self._set_phase('plan'),
            '/execute': lambda: self._set_phase('execute'),
            '/compact': self._cmd_compact,
            '/plugins': lambda: self._cmd_plugins(rest),
            '/resume': lambda: self._cmd_resume(rest),
            '/status': self._cmd_status,
            '/cancel': self._cmd_cancel,
        }
        if cmd == '/help':
            self._write(f'{_HELP_TEXT}\n')
        elif cmd == '/model':
            self._cmd_model(rest)
        elif cmd in async_handlers:
            await async_handlers[cmd]()
        else:
            self._write(f'Unknown command: {cmd}. Type /help for available commands.\n')
        return True

    def _close_stream_line(self, in_thinking: bool, in_text: bool) -> None:
        if in_thinking or in_text:
            self._write('\n')

    def _render_tool_or_terminal_event(
        self,
        event: TurnEvent,
        *,
        in_thinking: bool,
        in_text: bool,
    ) -> tuple[bool, bool]:
        kind = event.kind
        payload = event.payload
        self._close_stream_line(in_thinking, in_text)
        if kind == 'tool/call_started':
            tool_name = payload.get('tool_name', 'tool')
            self._write(_style(f'[tool:start] {tool_name}\n', ANSI_MAGENTA, use_color=self._use_color))
        elif kind == 'tool/call_finished':
            tool_name = payload.get('tool_name', 'tool')
            is_err = bool(payload.get('is_error', False))
            label = 'error' if is_err else 'done'
            color = ANSI_RED if is_err else ANSI_GREEN
            self._write(_style(f'[tool:{label}] {tool_name}\n', color, use_color=self._use_color))
        elif kind == 'run/failed':
            self._write_err(
                _style(f"[error] {payload.get('error', 'run failed')}\n", ANSI_RED, use_color=self._use_color)
            )
        elif kind == 'run/cancelled':
            self._write(_style('[run cancelled]\n', ANSI_YELLOW, use_color=self._use_color))
        return False, False

    def _render_event(
        self,
        event: TurnEvent,
        *,
        in_thinking: bool,
        in_text: bool,
        text_chunks: list[str],
    ) -> tuple[bool, bool]:
        kind = event.kind
        payload = event.payload
        if kind == 'assistant/thinking_delta':
            if not in_thinking:
                self._write(_style('[thinking] ', ANSI_DIM + ANSI_ITALIC, use_color=self._use_color))
            self._write(_style(str(payload.get('delta', '')), ANSI_DIM + ANSI_ITALIC, use_color=self._use_color))
            return True, in_text
        if kind == 'assistant/text_delta':
            if in_thinking:
                self._write('\n')
            delta = str(payload.get('delta', ''))
            text_chunks.append(delta)
            self._write(delta)
            return False, True
        if kind in ('tool/call_started', 'tool/call_finished', 'run/failed', 'run/cancelled'):
            return self._render_tool_or_terminal_event(event, in_thinking=in_thinking, in_text=in_text)
        return in_thinking, in_text

    async def _stream_until_pause_or_done(
        self,
        run_id: str,
        after_sequence: int,
        text_chunks: list[str],
    ) -> int:
        last_seq = after_sequence
        in_thinking = False
        in_text = False
        async for item in self._agent_loop().stream(run_id, owner_id=self.owner_id, after_sequence=after_sequence):
            if isinstance(item, EventPage):
                for ev in item.events:
                    if ev.sequence > last_seq:
                        last_seq = ev.sequence
                        in_thinking, in_text = self._render_event(
                            ev, in_thinking=in_thinking, in_text=in_text, text_chunks=text_chunks
                        )
                break
            if item.sequence > last_seq:
                last_seq = item.sequence
                in_thinking, in_text = self._render_event(
                    item, in_thinking=in_thinking, in_text=in_text, text_chunks=text_chunks
                )
        if in_thinking or in_text:
            self._write('\n')
        return last_seq

    async def _resolve_paused_run(self, status: RunStatus) -> None:
        checkpoint = await self._storage().load_checkpoint(status.run_id)
        cp_state = dict(checkpoint.state) if checkpoint is not None else {}
        paused_call_id = str(cp_state.get('paused_call_id') or '')
        pending = list(cp_state.get('pending_tool_calls') or ())
        paused_call = next((tc for tc in pending if str(tc.get('call_id')) == paused_call_id), None)
        if paused_call is None and pending:
            paused_call = pending[0]
            paused_call_id = str(paused_call.get('call_id', ''))

        tool_name = str(paused_call.get('name', 'tool')) if paused_call else 'tool'
        arguments = dict(paused_call.get('arguments') or {}) if paused_call else {}

        if status.status == 'waiting_approval':
            req = ApprovalRequest(
                request_id=paused_call_id or status.run_id,
                run_id=status.run_id,
                session_id=status.session_id,
                owner_id=self.owner_id,
                action=tool_name,
                tool_name=tool_name,
                arguments=arguments,
            )
            res = await self.approval.prompt_approval(req)
            await self._agent_loop().resume(
                status.run_id,
                owner_id=self.owner_id,
                resolution={
                    'call_id': paused_call_id,
                    'request_id': res.request_id,
                    'approved': res.approved,
                    'approver_id': res.approver_id,
                    'reason': res.reason,
                },
            )
            return

        question = str(arguments.get('question') or 'Input requested')
        raw_options = arguments.get('options') or ()
        options = tuple(str(o) for o in raw_options)
        answer = await self.approval.prompt_user_input(question, options=options)
        await self._agent_loop().resume(
            status.run_id,
            owner_id=self.owner_id,
            resolution={'answer': answer},
        )

    async def _run_stream_guarded(
        self,
        run_id: str,
        after_sequence: int,
        text_chunks: list[str],
    ) -> int:
        try:
            return await self._stream_until_pause_or_done(run_id, after_sequence, text_chunks)
        except KeyboardInterrupt as exc:
            raise asyncio.CancelledError('sigint') from exc

    async def _await_cancelled_status(self, run_id: str, after_sequence: int) -> RunStatus | None:
        async def _drain() -> None:
            async for _ in self._agent_loop().stream(
                run_id, owner_id=self.owner_id, after_sequence=after_sequence
            ):
                pass

        try:
            await asyncio.wait_for(_drain(), timeout=2.0)
        except TimeoutError:
            pass
        return await self._agent_loop().get_status(run_id, owner_id=self.owner_id)

    async def _drive_run_with_interrupts(self, run_id: str) -> RunStatus | None:
        text_chunks: list[str] = []
        last_seq = 0
        loop = asyncio.get_running_loop()
        previous_sigint: Any = None
        sigint_installed = False
        stream_task: asyncio.Task[int] | None = None

        def _on_sigint(_signum: int, _frame: Any) -> None:
            if stream_task is not None and not stream_task.done():
                loop.call_soon_threadsafe(stream_task.cancel)

        try:
            previous_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, _on_sigint)
            sigint_installed = True
        except (ValueError, OSError):
            sigint_installed = False

        try:
            while True:
                stream_task = asyncio.create_task(self._run_stream_guarded(run_id, last_seq, text_chunks))
                last_seq = await stream_task
                status = await self._agent_loop().get_status(run_id, owner_id=self.owner_id)
                if status is None or status.status not in ('waiting_approval', 'waiting_user_input'):
                    break
                await self._resolve_paused_run(status)
        except (KeyboardInterrupt, asyncio.CancelledError):
            await self._agent_loop().cancel(run_id, owner_id=self.owner_id, reason='sigint')
            cancelled = await self._await_cancelled_status(run_id, last_seq)
            self._write(_style(f'\n[Cancelled run {run_id}]\n', ANSI_YELLOW, use_color=self._use_color))
            return cancelled
        finally:
            if sigint_installed:
                signal.signal(signal.SIGINT, previous_sigint)

        if text_chunks:
            self.history.append(ChatMessage(role='assistant', content=(TextBlock(text=''.join(text_chunks)),)))
        return status

    async def run_turn(self, prompt: str) -> RunStatus | None:
        """Execute a single conversational user turn, streaming output and handling pauses/Ctrl+C."""
        await self.ensure_session()
        user_msg = ChatMessage(role='user', content=prompt)
        self.history.append(user_msg)

        run_id = f'run-{uuid.uuid4().hex[:12]}'
        self.active_run_id = run_id
        self.last_run_id = run_id
        binding = RunBinding(
            engine_type='harness.loop',
            engine_version='v1',
            engine_run_id=run_id,
            engine_thread_id=self.session_id,
            tool_contract_version='auto',
            skill_snapshot_version='auto',
        )
        req = StartRunRequest(
            run_id=run_id,
            session_id=self.session_id,
            owner_id=self.owner_id,
            messages=tuple(self.history),
            idempotency_key=f'cli-{run_id}',
            binding=binding,
            model=self.model,
            metadata={'plan_phase': self.phase},
        )
        try:
            await self._agent_loop().start(req)
            if self.phase != 'execute':
                await self._set_phase(self.phase)
            return await self._drive_run_with_interrupts(run_id)
        finally:
            self.active_run_id = None

    async def run_loop(self) -> int:
        """Run the interactive REPL prompt loop until /exit or EOF."""
        await self.ensure_session()
        banner = _style(
            f'mini-hermes harness | profile={self.app.resolved.profile_name} '
            f'| session={self.session_id} | model={self.model} | /help for commands',
            ANSI_BOLD,
            use_color=self._use_color,
        )
        self._write(f'{banner}\n')
        prompt_str = _style('harness> ', ANSI_CYAN + ANSI_BOLD, use_color=self._use_color)

        while True:
            try:
                line = await _call_input(self._input_fn, prompt_str)
            except EOFError:
                self._write('\n')
                return 0
            except KeyboardInterrupt:
                self._write('\nUse /exit or Ctrl+D to quit.\n')
                continue

            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith('/'):
                try:
                    keep_going = await self.handle_slash_command(stripped)
                except Exception as exc:
                    self._write_err(_style(f'[error] {exc}\n', ANSI_RED, use_color=self._use_color))
                    continue
                if not keep_going:
                    return 0
                continue

            await self.run_turn(stripped)
