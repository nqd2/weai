"""Deterministic LIFO effect scopes and updatable plugin fork scopes."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from harness.kernel.service import PluginMountError, ScopeDisposedError

Disposer = Callable[[], Awaitable[None] | None]


@dataclass(slots=True)
class _CleanupEntry:
    """Single cleanup step (either a disposer callback or a child EffectScope)."""

    disposer: Disposer | None = None
    child: EffectScope | None = None
    active: bool = True


async def _invoke_disposer(disposer: Disposer) -> None:
    result = disposer()
    if inspect.isawaitable(result):
        await result


class EffectScope:
    """Tracks resources and child scopes, tearing them down in deterministic LIFO order."""

    def __init__(self, name: str = 'root', parent: EffectScope | None = None) -> None:
        self.name = name
        self.parent = parent
        self._entries: list[_CleanupEntry] = []
        self._children: list[EffectScope] = []
        self._disposed = False
        self._disposing = False

    @property
    def disposed(self) -> bool:
        """Return True after dispose() has finished."""
        return self._disposed

    @property
    def disposing(self) -> bool:
        """Return True while dispose() is currently unwinding."""
        return self._disposing

    def _ensure_open(self) -> None:
        if self._disposed or self._disposing:
            raise ScopeDisposedError(f'Scope {self.name!r} is already disposed or disposing')

    def effect(self, disposer: Disposer) -> Callable[[], None]:
        """Register a sync or async cleanup callback to run on dispose() in LIFO order."""
        self._ensure_open()
        entry = _CleanupEntry(disposer=disposer)
        self._entries.append(entry)

        def _cancel() -> None:
            entry.active = False
            entry.disposer = None

        return _cancel

    def fork(self, name: str) -> EffectScope:
        """Create a child EffectScope bound to this scope's lifecycle."""
        self._ensure_open()
        child = EffectScope(name=name, parent=self)
        self._register_child(child)
        return child

    def _register_child(self, child: EffectScope) -> None:
        self._children.append(child)
        self._entries.append(_CleanupEntry(child=child))

    def _detach_child(self, child: EffectScope) -> None:
        if child in self._children:
            self._children.remove(child)

    async def _run_entry(self, entry: _CleanupEntry, errors: list[BaseException]) -> None:
        if not entry.active:
            return
        entry.active = False
        try:
            if entry.child is not None:
                await entry.child.dispose()
            elif entry.disposer is not None:
                await _invoke_disposer(entry.disposer)
        except Exception as exc:
            errors.append(exc)
        finally:
            entry.disposer = None
            entry.child = None

    async def dispose(self) -> None:
        """Dispose all child scopes and effects in strict LIFO order."""
        if self._disposed or self._disposing:
            return
        self._disposing = True
        if self.parent is not None:
            self.parent._detach_child(self)
        entries = list(self._entries)
        self._entries.clear()
        self._children.clear()

        errors: list[BaseException] = []
        for entry in reversed(entries):
            await self._run_entry(entry, errors)

        self._disposed = True
        self._disposing = False

        if len(errors) == 1:
            raise errors[0]
        if len(errors) > 1:
            raise ExceptionGroup(f'Errors while disposing scope {self.name!r}', errors)

    async def __aenter__(self) -> EffectScope:
        self._ensure_open()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.dispose()


class ForkScope(EffectScope):
    """Plugin-instance scope returned by Context.plugin() supporting live config updates."""

    def __init__(
        self,
        *,
        name: str,
        parent: EffectScope | None,
        plugin: Any,
        config: Any,
        entry_id: str | None = None,
        updater: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(name=name, parent=parent)
        self.plugin = plugin
        self.config = config
        self.entry_id = entry_id
        self.active = False
        self._updater = updater

    async def update(self, new_config: Any) -> None:
        """Live-update this plugin fork with new_config, rolling back on failure."""
        self._ensure_open()
        if self._updater is None:
            raise PluginMountError(f'ForkScope {self.name!r} does not have an update handler')
        await self._updater(new_config)
