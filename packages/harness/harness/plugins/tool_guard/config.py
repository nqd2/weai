"""Configuration, type aliases, and exceptions for the tool_guard plugin."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from harness.seams.approval import ApprovalRequest, ApprovalResolution

PermissionMode = Literal['plan', 'ask', 'auto-edit', 'full']
ApprovalHandler = Callable[[ApprovalRequest], Awaitable[ApprovalResolution] | ApprovalResolution]

_DEFAULT_AUTO_EDIT_TOOLS: tuple[str, ...] = ('write_file', 'edit_file')
_DEFAULT_MAX_OUTPUT_CHARS = 16_000


class ToolApprovalRequiredError(RuntimeError):
    """Raised when a tool requires interactive approval and the run supports pausing."""

    pause_state: str = 'waiting_approval'

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__(request.reason or f'Approval required for tool {request.tool_name!r}')
        self.request = request


class ToolOutcomeUnknownError(RuntimeError):
    """Raised when an external/mutating tool failure leaves its side effect uncertain."""

    is_quarantined: bool = True

    def __init__(self, message: str, *, invocation_key: str | None = None) -> None:
        super().__init__(message)
        self.invocation_key = invocation_key


@dataclass(frozen=True, slots=True)
class ToolGuardConfig:
    """Configuration for ToolGuardLedgerPlugin."""

    mode: PermissionMode = 'ask'
    allow_patterns: tuple[str, ...] = ()
    ask_patterns: tuple[str, ...] = ()
    deny_patterns: tuple[str, ...] = ()
    auto_edit_tools: tuple[str, ...] = _DEFAULT_AUTO_EDIT_TOOLS
    max_output_chars: int = _DEFAULT_MAX_OUTPUT_CHARS
    approval_handler: ApprovalHandler | None = None
    provide_approval_service: bool = True


def resolve_config(config: Any) -> ToolGuardConfig:
    """Normalize raw plugin config into a ToolGuardConfig instance."""
    if config is None:
        return ToolGuardConfig()
    if isinstance(config, ToolGuardConfig):
        return config
    if isinstance(config, Mapping):
        return ToolGuardConfig(
            mode=config.get('mode', 'ask'),
            allow_patterns=tuple(str(p) for p in config.get('allow_patterns', ())),
            ask_patterns=tuple(str(p) for p in config.get('ask_patterns', ())),
            deny_patterns=tuple(str(p) for p in config.get('deny_patterns', ())),
            auto_edit_tools=tuple(str(t) for t in config.get('auto_edit_tools', _DEFAULT_AUTO_EDIT_TOOLS)),
            max_output_chars=int(config.get('max_output_chars', _DEFAULT_MAX_OUTPUT_CHARS)),
            approval_handler=config.get('approval_handler'),
            provide_approval_service=bool(config.get('provide_approval_service', True)),
        )
    raise TypeError(f'Unsupported ToolGuardLedgerPlugin config: {type(config).__name__}')
