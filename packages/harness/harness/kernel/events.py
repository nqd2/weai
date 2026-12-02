"""Scoped typed EventBus supporting sync, async parallel/serial, bail, and waterfall dispatch."""

from __future__ import annotations

import asyncio
import inspect
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from harness.kernel.scope import EffectScope

T = TypeVar('T')
R = TypeVar('R')

_SEQ_COUNTER = itertools.count(1)
_UNSET = object()


@dataclass(slots=True)
class _Listener:
    event: str
    handler: Callable[..., Any]
    priority: int
    seq: int
    once: bool
    owner_bus: EventBus
    active: bool = True


async def _call_maybe_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


class EventBus:
    """Hierarchical event and middleware bus with EffectScope-bound auto-unsubscription."""

    def __init__(
        self,
        parent: EventBus | None = None,
        *,
        backing: EventBus | None = None,
        default_scope: EffectScope | None = None,
    ) -> None:
        self._parent = parent
        self._backing = backing
        self._default_scope = default_scope
        self._listeners: dict[str, list[_Listener]] = {}

    def scoped(self, scope: EffectScope) -> EventBus:
        """Return an EventBus view that binds registrations to scope while targeting this bus."""
        target = self._backing if self._backing is not None else self
        return EventBus(backing=target, default_scope=scope)

    def on(
        self,
        event: str,
        handler: Callable[..., Any],
        *,
        scope: EffectScope | None = None,
        priority: int = 0,
        once: bool = False,
    ) -> Callable[[], None]:
        """Register an event or middleware listener, auto-unsubscribing when scope disposes."""
        effective_scope = scope if scope is not None else self._default_scope
        if self._backing is not None:
            return self._backing.on(event, handler, scope=effective_scope, priority=priority, once=once)

        listener = _Listener(
            event=event,
            handler=handler,
            priority=priority,
            seq=next(_SEQ_COUNTER),
            once=once,
            owner_bus=self,
        )
        cancel_scope_entry: Callable[[], None] | None = None

        def unsubscribe() -> None:
            if listener.active:
                listener.active = False
                listener.owner_bus._remove_listener(event, listener)
            if cancel_scope_entry is not None:
                cancel_scope_entry()

        if effective_scope is not None:
            cancel_scope_entry = effective_scope.effect(unsubscribe)

        self._listeners.setdefault(event, []).append(listener)
        return unsubscribe

    def once(
        self,
        event: str,
        handler: Callable[..., Any],
        *,
        scope: EffectScope | None = None,
        priority: int = 0,
    ) -> Callable[[], None]:
        """Register a one-shot listener that unsubscribes on first dispatch or scope disposal."""
        return self.on(event, handler, scope=scope, priority=priority, once=True)

    def _remove_listener(self, event: str, listener: _Listener) -> None:
        bucket = self._listeners.get(event)
        if not bucket:
            return
        if listener in bucket:
            bucket.remove(listener)
        if not bucket:
            self._listeners.pop(event, None)

    def _collect_listeners(self, event: str) -> list[_Listener]:
        if self._backing is not None:
            return self._backing._collect_listeners(event)
        collected: list[_Listener] = []
        bus: EventBus | None = self
        while bus is not None:
            collected.extend(item for item in bus._listeners.get(event, ()) if item.active)
            bus = bus._parent
        collected.sort(key=lambda item: (item.priority, item.seq))
        for item in collected:
            if item.once:
                item.active = False
                item.owner_bus._remove_listener(event, item)
        return collected

    def emit(self, event: str, *args: Any, **kwargs: Any) -> None:
        """Synchronously invoke all listeners in priority/registration order."""
        for listener in self._collect_listeners(event):
            result = listener.handler(*args, **kwargs)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError(f'Async listener {listener.handler!r} cannot be used with sync emit({event!r})')

    async def parallel(self, event: str, *args: Any, **kwargs: Any) -> list[Any]:
        """Concurrently invoke all listeners and await all results."""
        listeners = self._collect_listeners(event)
        if not listeners:
            return []
        return list(await asyncio.gather(*[_call_maybe_async(item.handler, *args, **kwargs) for item in listeners]))

    async def serial(self, event: str, *args: Any, **kwargs: Any) -> list[Any]:
        """Sequentially invoke all listeners in priority/registration order."""
        results: list[Any] = []
        for listener in self._collect_listeners(event):
            results.append(await _call_maybe_async(listener.handler, *args, **kwargs))
        return results

    async def bail(self, event: str, *args: Any, **kwargs: Any) -> Any | None:
        """Sequentially invoke listeners and return the first non-None result."""
        for listener in self._collect_listeners(event):
            result = await _call_maybe_async(listener.handler, *args, **kwargs)
            if result is not None:
                return result
        return None

    async def waterfall(
        self,
        event: str,
        payload: T,
        terminal: Callable[[T], Awaitable[R] | R],
        *args: Any,
        **kwargs: Any,
    ) -> R:
        """Execute an onion middleware chain around terminal(payload)."""
        listeners = self._collect_listeners(event)

        async def _terminal_step(current: T) -> R:
            return await _call_maybe_async(terminal, current)

        next_step: Callable[[T], Awaitable[R]] = _terminal_step
        for listener in reversed(listeners):
            next_step = self._wrap_middleware(listener.handler, next_step, *args, **kwargs)

        return await next_step(payload)

    @staticmethod
    def _wrap_middleware(
        middleware: Callable[..., Any],
        downstream: Callable[[T], Awaitable[R]],
        *args: Any,
        **kwargs: Any,
    ) -> Callable[[T], Awaitable[R]]:
        async def _step(current: T) -> R:
            async def _next(updated: Any = _UNSET) -> R:
                next_payload = current if updated is _UNSET else updated
                return await downstream(next_payload)

            return await _call_maybe_async(middleware, current, _next, *args, **kwargs)

        return _step
