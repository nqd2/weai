"""External hook protocol plugin bridging hooks.json / config entries onto EventBus."""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import json
import shlex
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harness.seams.approval import ApprovalDecision
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.types import ChatMessage, ToolResultBlock

if TYPE_CHECKING:
    from harness.kernel.context import Context

HookEventName = Literal['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop']
HookCallback = Callable[[Mapping[str, Any]], Awaitable[Any] | Any]

_EVENT_TO_BUS: dict[HookEventName, str] = {
    'SessionStart': 'agent/turn-starting',
    'UserPromptSubmit': 'agent/pre-step',
    'PreToolUse': 'tool/guard',
    'PostToolUse': 'tool/execute',
    'Stop': 'agent/turn-stopping',
}


class HookBlockedError(PermissionError):
    """Raised when a fail-closed lifecycle hook denies or fails."""

    def __init__(self, handler_id: str, message: str) -> None:
        super().__init__(message)
        self.handler_id = handler_id


class HookEntryConfig(BaseModel):
    """Declarative specification for a single external or in-process hook handler."""

    model_config = ConfigDict(extra='forbid', frozen=True, arbitrary_types_allowed=True)

    handler_id: str = Field(min_length=1)
    event: HookEventName
    matcher: str | None = None
    command: str | tuple[str, ...] | None = None
    handler: HookCallback | None = None
    timeout_s: float = Field(default=10.0, gt=0.0)
    fail_closed: bool | None = None
    enabled: bool = True

    @model_validator(mode='after')
    def _validate_target(self) -> HookEntryConfig:
        if self.command is None and self.handler is None:
            raise ValueError(f'Hook {self.handler_id!r} must define either command or handler')
        return self


class HookProtocolConfig(BaseModel):
    """Strict configuration schema for HookProtocolPlugin."""

    model_config = ConfigDict(extra='forbid', frozen=True, arbitrary_types_allowed=True)

    hooks_path: str | Path | None = None
    hooks: tuple[HookEntryConfig, ...] = ()
    default_timeout_s: float = Field(default=10.0, gt=0.0)
    fail_closed: bool = True
    pre_tool_priority: int = -50
    pre_step_priority: int = -80
    post_tool_priority: int = 0

    @model_validator(mode='before')
    @classmethod
    def _coerce_none(cls, data: Any) -> Any:
        return {} if data is None else data


def _resolve_config(config: Any) -> HookProtocolConfig:
    if config is None:
        return HookProtocolConfig()
    if isinstance(config, HookProtocolConfig):
        return config
    if isinstance(config, Mapping):
        return HookProtocolConfig.model_validate(dict(config))
    raise TypeError(f'Unsupported HookProtocolPlugin config: {type(config).__name__}')


def _coerce_entry(raw: Mapping[str, Any], *, idx: int, default_timeout: float) -> HookEntryConfig:
    handler_id = str(raw.get('handler_id') or raw.get('id') or f'hook-{idx}')
    cmd = raw.get('command')
    if isinstance(cmd, list):
        cmd = tuple(str(part) for part in cmd)
    return HookEntryConfig(
        handler_id=handler_id,
        event=raw['event'],
        matcher=raw.get('matcher'),
        command=cmd,
        handler=raw.get('handler'),
        timeout_s=float(raw.get('timeout_s', default_timeout)),
        fail_closed=raw.get('fail_closed'),
        enabled=bool(raw.get('enabled', True)),
    )


def _expand_event_map(raw_map: Mapping[str, Any], default_timeout: float) -> list[HookEntryConfig]:
    entries: list[HookEntryConfig] = []
    idx = 0
    for event_name, group in raw_map.items():
        if event_name not in _EVENT_TO_BUS or not isinstance(group, Sequence):
            continue
        for item in group:
            if not isinstance(item, Mapping):
                continue
            nested = item.get('hooks')
            if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
                matcher = item.get('matcher')
                for sub in nested:
                    if isinstance(sub, Mapping):
                        merged = dict(sub)
                        merged.setdefault('event', event_name)
                        merged.setdefault('matcher', matcher)
                        entries.append(_coerce_entry(merged, idx=idx, default_timeout=default_timeout))
                        idx += 1
            else:
                merged = dict(item)
                merged.setdefault('event', event_name)
                entries.append(_coerce_entry(merged, idx=idx, default_timeout=default_timeout))
                idx += 1
    return entries


def _load_hooks_file(path: str | Path, default_timeout: float) -> list[HookEntryConfig]:
    file_path = Path(path)
    raw = json.loads(file_path.read_text(encoding='utf-8'))
    if isinstance(raw, list):
        return [
            _coerce_entry(item, idx=i, default_timeout=default_timeout)
            for i, item in enumerate(raw)
            if isinstance(item, Mapping)
        ]
    if isinstance(raw, Mapping):
        if 'hooks' in raw and isinstance(raw['hooks'], list):
            return [
                _coerce_entry(item, idx=i, default_timeout=default_timeout)
                for i, item in enumerate(raw['hooks'])
                if isinstance(item, Mapping)
            ]
        return _expand_event_map(raw, default_timeout)
    raise ValueError(f'Unsupported hooks.json structure in {file_path}')


def _matches_hook(entry: HookEntryConfig, tool_name: str | None) -> bool:
    if not entry.enabled:
        return False
    if entry.matcher is None or entry.matcher == '*':
        return True
    if not tool_name:
        return False
    return fnmatch.fnmatchcase(tool_name, entry.matcher)


def _extract_run_ids(payload: Mapping[str, Any]) -> tuple[str, str]:
    exec_ctx = payload.get('ctx')
    run_id = str(payload.get('run_id') or getattr(exec_ctx, 'run_id', '') or '')
    session_id = str(payload.get('session_id') or getattr(exec_ctx, 'session_id', '') or '')
    return run_id, session_id


def _sanitize_for_json(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _sanitize_for_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_for_json(item) for item in value]
    if isinstance(value, ChatMessage):
        return {'role': value.role, 'content': _sanitize_for_json(value.content)}
    if isinstance(value, ToolResultBlock):
        return {'call_id': value.call_id, 'name': value.name, 'content': str(value.content), 'is_error': value.is_error}
    return str(value)


async def _run_command_hook(
    command: str | tuple[str, ...],
    hook_input: Mapping[str, Any],
) -> dict[str, Any]:
    argv = shlex.split(command) if isinstance(command, str) else list(command)
    if not argv:
        raise ValueError('Hook command must be non-empty')
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdin_bytes = json.dumps(_sanitize_for_json(hook_input), ensure_ascii=False).encode('utf-8')
    try:
        stdout_b, stderr_b = await proc.communicate(stdin_bytes)
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise

    stdout_text = stdout_b.decode('utf-8', errors='replace').strip()
    stderr_text = stderr_b.decode('utf-8', errors='replace').strip()
    if proc.returncode == 2:
        return {'decision': 'deny', 'reason': stderr_text or stdout_text or 'Blocked by hook (exit 2)'}
    if proc.returncode != 0:
        raise RuntimeError(f'Hook command exited with {proc.returncode}: {stderr_text or stdout_text}')
    if not stdout_text:
        return {'decision': 'allow'}
    parsed = json.loads(stdout_text)
    return dict(parsed) if isinstance(parsed, Mapping) else {'decision': 'allow', 'output': parsed}


async def _invoke_hook_entry(entry: HookEntryConfig, hook_input: Mapping[str, Any]) -> dict[str, Any]:
    async def _run() -> Any:
        if entry.handler is not None:
            res = entry.handler(hook_input)
            return await res if inspect.isawaitable(res) else res
        assert entry.command is not None
        return await _run_command_hook(entry.command, hook_input)

    raw = await asyncio.wait_for(_run(), timeout=entry.timeout_s)
    if raw is None:
        return {'decision': 'allow'}
    if isinstance(raw, ApprovalDecision):
        return {'decision': raw.decision, 'reason': raw.reason}
    if isinstance(raw, Mapping):
        return dict(raw)
    return {'decision': 'allow', 'output': raw}


def _interpret_guard_outcome(handler_id: str, outcome: Mapping[str, Any]) -> ApprovalDecision | None:
    if outcome.get('blocked') is True or outcome.get('allow') is False:
        return ApprovalDecision(
            decision='deny',
            reason=str(outcome.get('reason') or f'Denied by PreToolUse hook {handler_id!r}'),
        )
    decision = outcome.get('decision')
    if decision == 'deny':
        return ApprovalDecision(
            decision='deny',
            reason=str(outcome.get('reason') or f'Denied by PreToolUse hook {handler_id!r}'),
        )
    if decision == 'ask':
        return ApprovalDecision(
            decision='ask',
            reason=str(outcome.get('reason') or f'Approval requested by PreToolUse hook {handler_id!r}'),
        )
    return None


class _HookDispatcher:
    """Bridges configured hooks onto EventBus with durable correlated telemetry."""

    def __init__(
        self,
        ctx: Context,
        config: HookProtocolConfig,
        entries: Sequence[HookEntryConfig],
    ) -> None:
        self._ctx = ctx
        self._config = config
        self._entries = tuple(entries)

    def _by_event(self, event: HookEventName, tool_name: str | None = None) -> tuple[HookEntryConfig, ...]:
        return tuple(e for e in self._entries if e.event == event and _matches_hook(e, tool_name))

    async def _emit_durable(
        self,
        *,
        kind: str,
        run_id: str,
        session_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        storage: StorageService | None = self._ctx.try_get(STORAGE_SERVICE)
        if storage is not None and run_id:
            try:
                status = await storage.get_run_status(run_id)
                if status is not None:
                    event = await storage.append_event(
                        run_id,
                        session_id=status.session_id or session_id or run_id,
                        kind=kind,
                        payload=payload,
                    )
                    self._ctx.events.emit('session/event', event)
            except Exception as exc:
                if type(exc).__name__ not in ('RunNotFoundError', 'StorageAccessError'):
                    raise
        self._ctx.events.emit(kind, dict(payload))

    async def _execute_one(
        self,
        entry: HookEntryConfig,
        *,
        run_id: str,
        session_id: str,
        tool_name: str | None,
        hook_input: Mapping[str, Any],
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        correlation_id = uuid.uuid4().hex
        bus_event = _EVENT_TO_BUS[entry.event]
        await self._emit_durable(
            kind='hook.invoked',
            run_id=run_id,
            session_id=session_id,
            payload={
                'correlation_id': correlation_id,
                'handler_id': entry.handler_id,
                'hook_event': entry.event,
                'bus_event': bus_event,
                'run_id': run_id,
                'session_id': session_id,
                'tool_name': tool_name,
            },
        )
        t0 = time.monotonic()
        status = 'ok'
        outcome: dict[str, Any] | None = None
        error_text: str | None = None
        try:
            outcome = await _invoke_hook_entry(entry, hook_input)
            if outcome.get('decision') == 'deny' or outcome.get('blocked') is True or outcome.get('allow') is False:
                status = 'denied'
        except TimeoutError:
            status = 'timeout'
            error_text = f'Hook {entry.handler_id!r} timed out after {entry.timeout_s}s'
        except Exception as exc:
            status = 'error'
            error_text = f'{type(exc).__name__}: {exc}'
        duration_ms = round((time.monotonic() - t0) * 1000.0, 2)
        await self._emit_durable(
            kind='hook.result',
            run_id=run_id,
            session_id=session_id,
            payload={
                'correlation_id': correlation_id,
                'handler_id': entry.handler_id,
                'hook_event': entry.event,
                'bus_event': bus_event,
                'run_id': run_id,
                'session_id': session_id,
                'tool_name': tool_name,
                'status': status,
                'decision': outcome.get('decision') if outcome else None,
                'duration_ms': duration_ms,
                'error': error_text,
            },
        )
        return status, outcome, error_text

    def _is_fail_closed(self, entry: HookEntryConfig) -> bool:
        return self._config.fail_closed if entry.fail_closed is None else entry.fail_closed

    async def on_session_start(self, payload: Mapping[str, Any]) -> None:
        """Dispatch SessionStart hooks on agent/turn-starting."""
        run_id, session_id = _extract_run_ids(payload)
        for entry in self._by_event('SessionStart'):
            hook_input = {'event': 'SessionStart', 'run_id': run_id, 'session_id': session_id, 'payload': payload}
            status, _, err = await self._execute_one(
                entry, run_id=run_id, session_id=session_id, tool_name=None, hook_input=hook_input
            )
            if status in ('timeout', 'error') and self._is_fail_closed(entry):
                raise HookBlockedError(entry.handler_id, err or f'SessionStart hook {entry.handler_id!r} failed')

    async def on_user_prompt_submit(self, payload: Any, nxt: Callable[[Any], Any]) -> Any:
        """Dispatch UserPromptSubmit hooks on agent/pre-step waterfall."""
        if not isinstance(payload, dict):
            return await nxt(payload)
        run_id, session_id = _extract_run_ids(payload)
        for entry in self._by_event('UserPromptSubmit'):
            hook_input = {
                'event': 'UserPromptSubmit',
                'run_id': run_id,
                'session_id': session_id,
                'step': payload.get('step'),
                'messages': payload.get('messages', ()),
            }
            status, outcome, err = await self._execute_one(
                entry, run_id=run_id, session_id=session_id, tool_name=None, hook_input=hook_input
            )
            if status in ('timeout', 'error'):
                if self._is_fail_closed(entry):
                    raise HookBlockedError(
                        entry.handler_id, err or f'UserPromptSubmit hook {entry.handler_id!r} failed'
                    )
                continue
            if outcome and (outcome.get('decision') == 'deny' or outcome.get('blocked') is True):
                raise HookBlockedError(
                    entry.handler_id, str(outcome.get('reason') or f'Blocked by {entry.handler_id!r}')
                )
            extra = outcome.get('additional_context') if outcome else None
            if isinstance(extra, str) and extra.strip():
                msgs = list(payload.get('messages') or ())
                msgs.append(
                    ChatMessage(role='developer', content=extra, metadata={'source': f'hook:{entry.handler_id}'})
                )
                payload['messages'] = msgs
        return await nxt(payload)

    async def on_pre_tool_use(self, payload: Mapping[str, Any]) -> ApprovalDecision | None:
        """Dispatch PreToolUse hooks on tool/guard bail with fail-closed enforcement."""
        tool_name = str(payload.get('tool_name', ''))
        run_id, session_id = _extract_run_ids(payload)
        arguments = payload.get('arguments') or {}
        for entry in self._by_event('PreToolUse', tool_name=tool_name):
            hook_input = {
                'event': 'PreToolUse',
                'run_id': run_id,
                'session_id': session_id,
                'tool_name': tool_name,
                'arguments': arguments,
            }
            status, outcome, err = await self._execute_one(
                entry, run_id=run_id, session_id=session_id, tool_name=tool_name, hook_input=hook_input
            )
            if status in ('timeout', 'error'):
                if self._is_fail_closed(entry):
                    return ApprovalDecision(
                        decision='deny',
                        reason=f'PreToolUse hook {entry.handler_id!r} failed (fail-closed): {err}',
                    )
                continue
            if outcome is not None:
                decision = _interpret_guard_outcome(entry.handler_id, outcome)
                if decision is not None:
                    return decision
        return None

    async def on_post_tool_use(self, payload: Any, nxt: Callable[[Any], Any]) -> Any:
        """Dispatch PostToolUse hooks after tool/execute terminal execution."""
        result = await nxt(payload)
        if not isinstance(payload, Mapping):
            return result
        tool_name = str(payload.get('name', ''))
        run_id, session_id = _extract_run_ids(payload)
        for entry in self._by_event('PostToolUse', tool_name=tool_name):
            hook_input = {
                'event': 'PostToolUse',
                'run_id': run_id,
                'session_id': session_id,
                'tool_name': tool_name,
                'arguments': payload.get('arguments') or {},
                'result': result,
            }
            status, _, err = await self._execute_one(
                entry, run_id=run_id, session_id=session_id, tool_name=tool_name, hook_input=hook_input
            )
            if status in ('timeout', 'error') and self._is_fail_closed(entry):
                raise HookBlockedError(entry.handler_id, err or f'PostToolUse hook {entry.handler_id!r} failed')
        return result

    async def on_stop(self, stop_ctx: Mapping[str, Any]) -> dict[str, Any] | None:
        """Dispatch Stop hooks on agent/turn-stopping."""
        run_id, session_id = _extract_run_ids(stop_ctx)
        follow_ups: list[ChatMessage] = []
        for entry in self._by_event('Stop'):
            hook_input = {
                'event': 'Stop',
                'run_id': run_id,
                'session_id': session_id,
                'step': stop_ctx.get('step'),
                'messages': stop_ctx.get('messages', ()),
            }
            status, outcome, err = await self._execute_one(
                entry, run_id=run_id, session_id=session_id, tool_name=None, hook_input=hook_input
            )
            if status in ('timeout', 'error') and self._is_fail_closed(entry):
                raise HookBlockedError(entry.handler_id, err or f'Stop hook {entry.handler_id!r} failed')
            if outcome:
                prompt = outcome.get('follow_up_prompt') or outcome.get('continue_prompt')
                if isinstance(prompt, str) and prompt.strip():
                    follow_ups.append(ChatMessage(role='user', content=prompt))
        return {'follow_up_messages': follow_ups} if follow_ups else None


class HookProtocolPlugin:
    """Plugin bridging declarative hooks onto EventBus with durable correlated events."""

    name: str = 'hooks'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = HookProtocolConfig

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Load configured hooks and bind listeners onto EventBus."""
        resolved = _resolve_config(config)
        entries: list[HookEntryConfig] = list(resolved.hooks)
        if resolved.hooks_path is not None:
            entries.extend(_load_hooks_file(resolved.hooks_path, resolved.default_timeout_s))

        dispatcher = _HookDispatcher(ctx, resolved, entries)
        ctx.events.on('agent/turn-starting', dispatcher.on_session_start)
        ctx.events.on('agent/pre-step', dispatcher.on_user_prompt_submit, priority=resolved.pre_step_priority)
        ctx.events.on('tool/guard', dispatcher.on_pre_tool_use, priority=resolved.pre_tool_priority)
        ctx.events.on('tool/execute', dispatcher.on_post_tool_use, priority=resolved.post_tool_priority)
        ctx.events.on('agent/turn-stopping', dispatcher.on_stop)
