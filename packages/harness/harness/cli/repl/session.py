from __future__ import annotations

import asyncio
import signal
import uuid
from pathlib import Path
from typing import IO, Any

from harness.bootstrap import HarnessApp
from harness.cli.repl.ansi import ANSI_BOLD, ANSI_CYAN, ANSI_RED, ANSI_YELLOW, _style
from harness.cli.repl.approvals import InputFn, ReplApprovalController, _call_input, _default_stdin_input
from harness.cli.repl.commands import dispatch_slash_command
from harness.cli.repl.renderer import ReplRenderer
from harness.seams.agent_loop import AGENT_LOOP_SERVICE, AgentLoopService, StartRunRequest
from harness.seams.approval import ApprovalRequest
from harness.seams.plan import ExecutionPhase
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import (
    ChatMessage,
    ConversationEngineBinding,
    EventPage,
    RunBinding,
    RunStatus,
    SessionRecord,
    TextBlock,
)


class ReplSession(ReplRenderer):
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
        super().__init__(out=out, err=err, use_color=use_color)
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

    async def handle_slash_command(self, line: str) -> bool:
        return await dispatch_slash_command(self, line)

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
