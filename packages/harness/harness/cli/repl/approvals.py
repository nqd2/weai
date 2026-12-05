from __future__ import annotations

import asyncio
import difflib
import inspect
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any

from harness.bootstrap import HarnessApp
from harness.cli.repl.ansi import ANSI_BOLD, ANSI_CYAN, ANSI_DIM, ANSI_YELLOW, _style, format_colored_diff
from harness.plugins.tool_guard.policy import GuardedApprovalService
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest, ApprovalResolution

InputFn = Callable[[str], Awaitable[str] | str]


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
        if allow:
            approval_service.update_policy(add_allow=(tool_name,))
        else:
            approval_service.update_policy(add_deny=(tool_name,))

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
