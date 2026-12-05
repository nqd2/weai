from __future__ import annotations

import os
from typing import IO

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


def _supports_ansi(out: IO[str]) -> bool:
    if os.environ.get('NO_COLOR'):
        return False
    isatty = getattr(out, 'isatty', None)
    return bool(callable(isatty) and isatty())
