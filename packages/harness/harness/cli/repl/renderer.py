from __future__ import annotations

import sys
from typing import IO

from harness.cli.repl.ansi import (
    ANSI_DIM,
    ANSI_GREEN,
    ANSI_ITALIC,
    ANSI_MAGENTA,
    ANSI_RED,
    ANSI_YELLOW,
    _style,
    _supports_ansi,
)
from harness.seams.types import TurnEvent


class ReplRenderer:
    """Write terminal output and render streamed turn events."""

    def __init__(self, *, out: IO[str] | None, err: IO[str] | None, use_color: bool | None) -> None:
        self._out = out or sys.stdout
        self._err = err or sys.stderr
        self._use_color = _supports_ansi(self._out) if use_color is None else use_color

    def _write(self, text: str) -> None:
        self._out.write(text)
        self._out.flush()

    def _write_err(self, text: str) -> None:
        self._err.write(text)
        self._err.flush()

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
