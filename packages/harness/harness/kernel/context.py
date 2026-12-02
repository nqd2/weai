"""Hierarchical scoped context, reactive dependency injection, and plugin lifecycle."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

from harness.kernel.events import EventBus
from harness.kernel.scope import EffectScope, ForkScope
from harness.kernel.service import (
    Plugin,
    PluginMeta,
    PluginMountError,
    ServiceKey,
    ServiceNotFoundError,
    extract_plugin_meta,
)

T = TypeVar('T')

_MISSING = object()


def _get_running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _validate_config(schema: type[Any] | None, config: Any) -> Any:
    if schema is None:
        return config
    if isinstance(schema, type) and isinstance(config, schema):
        return config
    try:
        if hasattr(schema, 'model_validate'):
            return schema.model_validate(config)
        if isinstance(config, dict):
            return schema(**config)
        return schema(config)
    except Exception as exc:
        raise PluginMountError(f'Config validation failed for {schema!r}: {exc}') from exc


async def _invoke_maybe_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


class _InjectWatcher:
    """Tracks required/optional ServiceKeys and manages reactive activation scopes."""

    def __init__(
        self,
        *,
        ctx: Context,
        watcher_scope: EffectScope,
        required: tuple[ServiceKey[Any], ...],
        optional: tuple[ServiceKey[Any], ...],
        callback: Callable[[Context], Awaitable[None] | None],
        on_activation_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.ctx = ctx
        self.watcher_scope = watcher_scope
        self.required = required
        self.optional = optional
        self.watched_keys = frozenset((*required, *optional))
        self.callback = callback
        self.on_activation_change = on_activation_change
        self.active_scope: EffectScope | None = None
        self.last_snapshot: tuple[tuple[bool, int], ...] | None = None
        self._lock: asyncio.Lock | None = None
        self._closed = False

        watcher_scope.effect(self._close)

    def _close(self) -> None:
        self._closed = True
        self.ctx._watchers.discard(self)
        self._set_active_flag(False)
        self.active_scope = None

    def _set_active_flag(self, value: bool) -> None:
        if self.on_activation_change is not None:
            self.on_activation_change(value)

    def _snapshot(self) -> tuple[bool, tuple[tuple[bool, int], ...]]:
        req_ok = True
        items: list[tuple[bool, int]] = []
        for key in self.required:
            found, impl = self.ctx._lookup_entry(key)
            if not found:
                req_ok = False
            items.append((found, id(impl) if found else 0))
        for key in self.optional:
            found, impl = self.ctx._lookup_entry(key)
            items.append((found, id(impl) if found else 0))
        return req_ok, tuple(items)

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def trigger(self) -> None:
        """Reconcile activation state synchronously if possible, or schedule on the event loop."""
        if self._closed or self.watcher_scope.disposed or self.watcher_scope.disposing:
            return
        req_ok, snap = self._snapshot()
        if not req_ok and self.active_scope is None:
            self.last_snapshot = None
            return
        if req_ok and self.active_scope is not None and snap == self.last_snapshot:
            return

        loop = _get_running_loop()
        if loop is not None:
            if self.active_scope is None and req_ok and not inspect.iscoroutinefunction(self.callback):
                if self._try_activate_sync(snap):
                    return
            task = loop.create_task(self.reconcile())
            self.ctx._register_pending_task(task)
            return

        if self.active_scope is None and req_ok and not inspect.iscoroutinefunction(self.callback):
            self._activate_sync(snap)

    def _try_activate_sync(self, snap: tuple[tuple[bool, int], ...]) -> bool:
        cb_scope = self.watcher_scope.fork('inject-active')
        cb_ctx = self.ctx._derive_plugin_view(scope=cb_scope, scope_level='inject')
        self.active_scope = cb_scope
        self.last_snapshot = snap
        res = self.callback(cb_ctx)
        if inspect.isawaitable(res):
            loop = _get_running_loop()
            assert loop is not None
            task = loop.create_task(self._finish_awaitable(cb_scope, res))
            self.ctx._register_pending_task(task)
            return True
        self._set_active_flag(True)
        return True

    async def _finish_awaitable(self, cb_scope: EffectScope, awaitable: Awaitable[None]) -> None:
        try:
            await awaitable
        except Exception:
            if self.active_scope is cb_scope:
                self.active_scope = None
                self.last_snapshot = None
                self._set_active_flag(False)
            await cb_scope.dispose()
            raise
        if self.active_scope is cb_scope:
            self._set_active_flag(True)

    def _activate_sync(self, snap: tuple[tuple[bool, int], ...]) -> None:
        cb_scope = self.watcher_scope.fork('inject-active')
        cb_ctx = self.ctx._derive_plugin_view(scope=cb_scope, scope_level='inject')
        self.active_scope = cb_scope
        self.last_snapshot = snap
        res = self.callback(cb_ctx)
        if inspect.isawaitable(res):
            if inspect.iscoroutine(res):
                res.close()
            raise RuntimeError('Async inject callback requires a running asyncio event loop')
        self._set_active_flag(True)

    async def reconcile(self) -> None:
        """Dispose stale activation scope and run callback if all required services exist."""
        if self._closed or self.watcher_scope.disposed or self.watcher_scope.disposing:
            return
        async with self._get_lock():
            if self._closed or self.watcher_scope.disposed or self.watcher_scope.disposing:
                return
            req_ok, snap = self._snapshot()
            if req_ok and self.active_scope is not None and snap == self.last_snapshot:
                return
            await self._dispose_active()
            if not req_ok:
                self.last_snapshot = None
                return
            await self._activate_async(snap)

    async def _dispose_active(self) -> None:
        if self.active_scope is None:
            return
        old = self.active_scope
        self.active_scope = None
        self._set_active_flag(False)
        await old.dispose()

    async def _activate_async(self, snap: tuple[tuple[bool, int], ...]) -> None:
        cb_scope = self.watcher_scope.fork('inject-active')
        cb_ctx = self.ctx._derive_plugin_view(scope=cb_scope, scope_level='inject')
        self.active_scope = cb_scope
        self.last_snapshot = snap
        try:
            await _invoke_maybe_async(self.callback, cb_ctx)
        except Exception:
            self.active_scope = None
            self.last_snapshot = None
            self._set_active_flag(False)
            await cb_scope.dispose()
            raise
        self._set_active_flag(True)


class _PluginController:
    """Manages mount, reactive rebind, and live update with rollback for a ForkScope."""

    def __init__(
        self,
        *,
        host_ctx: Context,
        fork_scope: ForkScope,
        fork_ctx: Context,
        plugin: Plugin | Callable[..., Any],
        meta: PluginMeta,
    ) -> None:
        self.host_ctx = host_ctx
        self.fork_scope = fork_scope
        self.fork_ctx = fork_ctx
        self.plugin = plugin
        self.meta = meta
        self.mount_scope: EffectScope | None = None

    async def mount(self, config: Any) -> None:
        """Validate config and mount the plugin onto fork_scope."""
        validated = _validate_config(self.meta.config_schema, config)
        self.fork_scope.config = validated
        await self._teardown_mount()

        mount_scope = self.fork_scope.fork('mount')
        self.mount_scope = mount_scope
        mount_ctx = self.fork_ctx._derive_plugin_view(scope=mount_scope, scope_level='plugin-mount')

        if self.meta.inject or self.meta.optional:
            watcher = mount_ctx._create_watcher(
                required=self.meta.inject,
                optional=self.meta.optional,
                callback=lambda c: self._apply_plugin(c, validated),
                on_activation_change=self._set_active,
                name='plugin-inject',
            )
            await watcher.reconcile()
            return

        await self._apply_direct(mount_ctx, validated)

    async def _apply_direct(self, mount_ctx: Context, validated: Any) -> None:
        try:
            await self._apply_plugin(mount_ctx, validated)
        except Exception:
            await self._teardown_mount()
            raise
        self._set_active(True)

    async def _apply_plugin(self, target_ctx: Context, validated: Any) -> None:
        apply_fn = self.plugin.apply if hasattr(self.plugin, 'apply') else self.plugin
        await _invoke_maybe_async(apply_fn, target_ctx, validated)

    def _set_active(self, active: bool) -> None:
        self.fork_scope.active = active

    async def _teardown_mount(self) -> None:
        self._set_active(False)
        if self.mount_scope is not None:
            old = self.mount_scope
            self.mount_scope = None
            await old.dispose()

    async def update(self, new_config: Any) -> None:
        """Live-update plugin configuration, rolling back to previous config on failure."""
        validated_new = _validate_config(self.meta.config_schema, new_config)
        prev_config = self.fork_scope.config
        try:
            await self.mount(validated_new)
        except Exception:
            await self._teardown_mount()
            self.fork_scope.config = prev_config
            await self.mount(prev_config)
            raise


class Context:
    """Hierarchical plugin container (`App -> User -> Session -> Run`) with scoped DI and events."""

    def __init__(
        self,
        name: str = 'app',
        *,
        scope_level: str = 'app',
        parent: Context | None = None,
        scope: EffectScope | None = None,
        events: EventBus | None = None,
        service_host: Context | None = None,
        principal: Any = None,
        session_id: str | None = None,
        workspace: Any = None,
        run_id: str | None = None,
        binding: Any = None,
    ) -> None:
        self.name = name
        self.scope_level = scope_level
        self.parent = parent
        self.scope = scope if scope is not None else EffectScope(name=name)
        self.events = (
            events
            if events is not None
            else EventBus(parent=parent.events if parent else None, default_scope=self.scope)
        )
        self._service_host: Context = service_host if service_host is not None else self

        self.principal = principal if principal is not None else (parent.principal if parent else None)
        self.session_id = session_id if session_id is not None else (parent.session_id if parent else None)
        self.workspace = workspace if workspace is not None else (parent.workspace if parent else None)
        self.run_id = run_id if run_id is not None else (parent.run_id if parent else None)
        self.binding = binding if binding is not None else (parent.binding if parent else None)

        self._services: dict[ServiceKey[Any], tuple[Any, object]] = {}
        self._children: list[Context] = []
        self._watchers: set[_InjectWatcher] = set()
        self._pending_tasks: set[asyncio.Task[None]] = set()

    @classmethod
    def root(cls, name: str = 'app') -> Context:
        """Create a top-level App Context."""
        return cls(name=name, scope_level='app')

    def _derive_isolated(
        self,
        *,
        scope: EffectScope,
        scope_level: str,
        principal: Any = None,
        session_id: str | None = None,
        workspace: Any = None,
        run_id: str | None = None,
        binding: Any = None,
    ) -> Context:
        child = Context(
            name=scope.name,
            scope_level=scope_level,
            parent=self._service_host,
            scope=scope,
            events=EventBus(parent=self.events, default_scope=scope),
            principal=principal,
            session_id=session_id,
            workspace=workspace,
            run_id=run_id,
            binding=binding,
        )
        self._service_host._children.append(child)
        scope.effect(lambda: self._service_host._detach_child(child))
        return child

    def _derive_plugin_view(self, *, scope: EffectScope, scope_level: str) -> Context:
        host = self._service_host
        view = Context(
            name=scope.name,
            scope_level=scope_level,
            parent=host.parent,
            scope=scope,
            events=host.events.scoped(scope),
            service_host=host,
            principal=host.principal,
            session_id=host.session_id,
            workspace=host.workspace,
            run_id=host.run_id,
            binding=host.binding,
        )
        host._children.append(view)
        scope.effect(lambda: host._detach_child(view))
        return view

    def _detach_child(self, child: Context) -> None:
        if child in self._children:
            self._children.remove(child)

    def _root_context(self) -> Context:
        root = self._service_host
        while root.parent is not None:
            root = root.parent._service_host
        return root

    def _register_pending_task(self, task: asyncio.Task[None]) -> None:
        root = self._root_context()
        root._pending_tasks.add(task)
        task.add_done_callback(root._pending_tasks.discard)

    async def settle(self) -> None:
        """Await any pending reactive inject tasks scheduled on this context hierarchy."""
        root = self._root_context()
        while root._pending_tasks:
            pending = list(root._pending_tasks)
            await asyncio.gather(*pending, return_exceptions=False)

    def provide(self, key: ServiceKey[T], impl: T) -> None:
        """Register or replace a service implementation, auto-unregistered when this scope disposes."""
        self.scope._ensure_open()
        host = self._service_host
        token = object()
        host._services[key] = (impl, token)
        self.scope.effect(lambda: host._unprovide(key, token))
        host._notify_service_change(key)

    def _unprovide(self, key: ServiceKey[Any], token: object) -> None:
        current = self._services.get(key)
        if current is not None and current[1] is token:
            self._services.pop(key, None)
            self._notify_service_change(key)

    def _lookup_entry(self, key: ServiceKey[Any]) -> tuple[bool, Any]:
        ctx: Context | None = self._service_host
        while ctx is not None:
            entry = ctx._services.get(key)
            if entry is not None:
                return True, entry[0]
            ctx = ctx.parent
        return False, _MISSING

    def get(self, key: ServiceKey[T]) -> T:
        """Resolve a service walking child -> parent; raise ServiceNotFoundError if absent."""
        found, impl = self._lookup_entry(key)
        if not found:
            raise ServiceNotFoundError(key)
        return impl

    def try_get(self, key: ServiceKey[T]) -> T | None:
        """Resolve a service walking child -> parent, or return None if absent."""
        found, impl = self._lookup_entry(key)
        return impl if found else None

    def _notify_service_change(self, key: ServiceKey[Any]) -> None:
        for watcher in list(self._watchers):
            if key in watcher.watched_keys:
                watcher.trigger()
        for child in list(self._children):
            if not child.scope.disposed:
                child._notify_service_change(key)

    def _create_watcher(
        self,
        *,
        required: Sequence[ServiceKey[Any]],
        optional: Sequence[ServiceKey[Any]],
        callback: Callable[[Context], Awaitable[None] | None],
        on_activation_change: Callable[[bool], None] | None = None,
        name: str = 'inject',
    ) -> _InjectWatcher:
        watcher_scope = self.scope.fork(name)
        watcher = _InjectWatcher(
            ctx=self,
            watcher_scope=watcher_scope,
            required=tuple(required),
            optional=tuple(optional),
            callback=callback,
            on_activation_change=on_activation_change,
        )
        self._watchers.add(watcher)
        return watcher

    def inject(
        self,
        required: Sequence[ServiceKey[Any]],
        callback: Callable[[Context], Awaitable[None] | None],
        optional: Sequence[ServiceKey[Any]] = (),
        *,
        name: str = 'inject',
    ) -> EffectScope:
        """Activate callback once all required services exist and re-run on swap/unmount."""
        self.scope._ensure_open()
        watcher = self._create_watcher(
            required=required,
            optional=optional,
            callback=callback,
            name=name,
        )
        watcher.trigger()
        return watcher.watcher_scope

    async def plugin(
        self,
        plugin: Plugin | Callable[..., Any],
        config: Any = None,
        *,
        entry_id: str | None = None,
    ) -> ForkScope:
        """Mount a plugin inside a ForkScope supporting live update(new_config) with rollback."""
        self.scope._ensure_open()
        meta = extract_plugin_meta(plugin)
        validated = _validate_config(meta.config_schema, config)
        fork_name = entry_id or meta.name

        fork_scope = ForkScope(
            name=fork_name,
            parent=self.scope,
            plugin=plugin,
            config=validated,
            entry_id=entry_id,
        )
        self.scope._register_child(fork_scope)
        fork_ctx = self._derive_plugin_view(scope=fork_scope, scope_level='plugin')
        controller = _PluginController(
            host_ctx=self._service_host,
            fork_scope=fork_scope,
            fork_ctx=fork_ctx,
            plugin=plugin,
            meta=meta,
        )
        fork_scope._updater = controller.update

        try:
            await controller.mount(validated)
        except Exception:
            await fork_scope.dispose()
            raise
        return fork_scope

    def fork_user(self, principal: Any) -> Context:
        """Create an isolated User child Context under the current Context."""
        self.scope._ensure_open()
        user_id = getattr(principal, 'user_id', None) or str(principal)
        child_scope = self.scope.fork(f'user:{user_id}')
        return self._derive_isolated(scope=child_scope, scope_level='user', principal=principal)

    def fork_session(self, session_id: str, workspace: Any = None) -> Context:
        """Create an isolated Session child Context preserving user principal."""
        self.scope._ensure_open()
        child_scope = self.scope.fork(f'session:{session_id}')
        return self._derive_isolated(
            scope=child_scope,
            scope_level='session',
            session_id=session_id,
            workspace=workspace,
        )

    def fork_run(self, run_id: str, binding: Any = None) -> Context:
        """Create an isolated Run child Context preserving user and session state."""
        self.scope._ensure_open()
        child_scope = self.scope.fork(f'run:{run_id}')
        return self._derive_isolated(
            scope=child_scope,
            scope_level='run',
            run_id=run_id,
            binding=binding,
        )

    async def dispose(self) -> None:
        """Dispose this Context's EffectScope in deterministic LIFO order."""
        await self.scope.dispose()
