"""Unit tests for the Cordis-inspired harness microkernel."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from harness.kernel import (
    Context,
    EffectScope,
    EventBus,
    PluginMeta,
    PluginMountError,
    ScopeDisposedError,
    ServiceKey,
    ServiceNotFoundError,
    extract_plugin_meta,
)


@dataclass
class _Principal:
    user_id: str
    role: str = 'user'


@dataclass
class _Cfg:
    greeting: str
    fail_on_apply: bool = False


class _ModelValidateCfg:
    def __init__(self, count: int) -> None:
        self.count = count

    @classmethod
    def model_validate(cls, data: Any) -> _ModelValidateCfg:
        if not isinstance(data, dict) or not isinstance(data.get('count'), int) or data['count'] < 0:
            raise ValueError('count must be a non-negative int')
        return cls(count=data['count'])


def test_service_key_and_plugin_meta() -> None:
    key_a: ServiceKey[str] = ServiceKey('greeting')
    key_b: ServiceKey[str] = ServiceKey('greeting', str)
    key_c: ServiceKey[int] = ServiceKey('count')

    assert key_a == key_b
    assert hash(key_a) == hash(key_b)
    assert key_a != key_c
    assert repr(key_a) == "ServiceKey('greeting')"

    def fn_plugin(ctx: Context, cfg: Any) -> None:
        pass

    fn_plugin.inject = (key_a,)  # type: ignore[attr-defined]
    fn_plugin.optional = (key_c,)  # type: ignore[attr-defined]
    meta = extract_plugin_meta(fn_plugin)
    assert meta == PluginMeta(
        name='fn_plugin',
        inject=(key_a,),
        optional=(key_c,),
        config_schema=None,
    )


async def test_effect_scope_lifo_and_partial_setup_teardown() -> None:
    order: list[str] = []
    scope = EffectScope('root')

    scope.effect(lambda: order.append('first'))
    child = scope.fork('child')
    child.effect(lambda: order.append('child-1'))

    async def async_disposer() -> None:
        await asyncio.sleep(0)
        order.append('child-2')

    child.effect(async_disposer)
    scope.effect(lambda: order.append('last'))

    await scope.dispose()
    await scope.dispose()  # idempotent

    assert order == ['last', 'child-2', 'child-1', 'first']
    assert scope.disposed is True
    assert child.disposed is True

    with pytest.raises(ScopeDisposedError):
        scope.effect(lambda: None)

    partial_order: list[str] = []
    with pytest.raises(RuntimeError, match='boom'):
        async with EffectScope('partial') as partial:
            partial.effect(lambda: partial_order.append('p1'))
            partial.effect(lambda: partial_order.append('p2'))
            raise RuntimeError('boom')

    assert partial_order == ['p2', 'p1']


async def test_effect_scope_collects_errors_and_continues_disposal() -> None:
    order: list[str] = []
    scope = EffectScope('err-scope')

    def fail_one() -> None:
        order.append('fail_one')
        raise ValueError('e1')

    def fail_two() -> None:
        order.append('fail_two')
        raise RuntimeError('e2')

    scope.effect(lambda: order.append('ok_bottom'))
    scope.effect(fail_one)
    scope.effect(fail_two)

    with pytest.raises(ExceptionGroup) as exc_info:
        await scope.dispose()

    assert len(exc_info.value.exceptions) == 2
    assert order == ['fail_two', 'fail_one', 'ok_bottom']


async def test_event_bus_modes_and_scope_unsubscription() -> None:
    bus = EventBus()
    scope = EffectScope('listeners')

    sync_log: list[str] = []
    bus.on('sync', lambda x: sync_log.append(f'p10:{x}'), scope=scope, priority=10)
    bus.on('sync', lambda x: sync_log.append(f'p0:{x}'), scope=scope, priority=0)
    bus.once('sync', lambda x: sync_log.append(f'once:{x}'), scope=scope, priority=-5)

    bus.emit('sync', 'a')
    bus.emit('sync', 'b')
    assert sync_log == ['once:a', 'p0:a', 'p10:a', 'p0:b', 'p10:b']

    async def bad_async_listener() -> None:
        await asyncio.sleep(0)

    bus.on('sync_err', bad_async_listener, scope=scope)
    with pytest.raises(TypeError, match='Async listener'):
        bus.emit('sync_err')

    # parallel
    started: list[str] = []

    async def par_a() -> str:
        started.append('a')
        await asyncio.sleep(0.01)
        return 'A'

    async def par_b() -> str:
        started.append('b')
        return 'B'

    bus.on('par', par_a, scope=scope)
    bus.on('par', par_b, scope=scope)
    assert await bus.parallel('par') == ['A', 'B']
    assert started == ['a', 'b']

    # serial & bail
    bail_calls: list[str] = []

    async def bail_none(val: int) -> Any:
        bail_calls.append('first')
        return None

    async def bail_hit(val: int) -> Any:
        bail_calls.append('second')
        return val * 2

    async def bail_never(val: int) -> Any:
        bail_calls.append('third')
        return 999

    bus.on('guard', bail_none, scope=scope)
    bus.on('guard', bail_hit, scope=scope)
    bus.on('guard', bail_never, scope=scope)
    assert await bus.bail('guard', 21) == 42
    assert bail_calls == ['first', 'second']
    assert await bus.serial('guard', 5) == [None, 10, 999]

    # waterfall onion order
    trace: list[str] = []

    async def mw_outer(payload: int, nxt: Any) -> int:
        trace.append(f'outer-in:{payload}')
        res = await nxt(payload + 1)
        trace.append(f'outer-out:{res}')
        return res * 10

    async def mw_inner(payload: int, nxt: Any) -> int:
        trace.append(f'inner-in:{payload}')
        res = await nxt(payload + 2)
        trace.append(f'inner-out:{res}')
        return res + 100

    bus.on('step', mw_outer, scope=scope, priority=1)
    bus.on('step', mw_inner, scope=scope, priority=2)

    out = await bus.waterfall('step', 10, lambda p: p * 2)
    assert out == ((10 + 1 + 2) * 2 + 100) * 10
    assert trace == ['outer-in:10', 'inner-in:11', 'inner-out:26', 'outer-out:126']

    # Auto-unsubscription on scope dispose
    await scope.dispose()
    sync_log.clear()
    bus.emit('sync', 'after')
    assert sync_log == []
    assert await bus.bail('guard', 1) is None


async def test_context_hierarchy_and_zero_cross_user_leakage(app_ctx: Context) -> None:
    app_key: ServiceKey[str] = ServiceKey('app_svc')
    user_key: ServiceKey[str] = ServiceKey('user_svc')
    session_key: ServiceKey[str] = ServiceKey('session_svc')

    app_ctx.provide(app_key, 'global')

    alice_ctx = app_ctx.fork_user(_Principal('alice'))
    bob_ctx = app_ctx.fork_user(_Principal('bob'))

    alice_ctx.provide(user_key, 'alice-secret')
    alice_session = alice_ctx.fork_session('sess-1', workspace='/tmp/alice')
    alice_session.provide(session_key, 'sess-val')
    alice_run = alice_session.fork_run('run-1', binding='v1')

    assert alice_run.principal == _Principal('alice')
    assert alice_run.session_id == 'sess-1'
    assert alice_run.workspace == '/tmp/alice'
    assert alice_run.run_id == 'run-1'
    assert alice_run.binding == 'v1'

    assert alice_run.get(app_key) == 'global'
    assert alice_run.get(user_key) == 'alice-secret'
    assert alice_run.get(session_key) == 'sess-val'

    # Bob cannot see Alice's services or session state
    assert bob_ctx.get(app_key) == 'global'
    assert bob_ctx.try_get(user_key) is None
    assert bob_ctx.try_get(session_key) is None
    with pytest.raises(ServiceNotFoundError):
        bob_ctx.get(user_key)

    # Event isolation: app listeners see both; Alice listeners never see Bob's events
    seen_app: list[str] = []
    seen_alice: list[str] = []
    seen_bob: list[str] = []
    app_ctx.events.on('turn', lambda who: seen_app.append(who))
    alice_ctx.events.on('turn', lambda who: seen_alice.append(who))
    bob_ctx.events.on('turn', lambda who: seen_bob.append(who))

    alice_run.events.emit('turn', 'alice')
    bob_ctx.events.emit('turn', 'bob')

    assert seen_app == ['alice', 'bob']
    assert seen_alice == ['alice']
    assert seen_bob == ['bob']

    # Child service shadowing & fallback after child dispose
    bob_ctx.provide(app_key, 'bob-override')
    assert bob_ctx.get(app_key) == 'bob-override'
    await bob_ctx.dispose()
    assert app_ctx.get(app_key) == 'global'


async def test_reactive_inject_activate_swap_and_unmount(app_ctx: Context) -> None:
    db_key: ServiceKey[str] = ServiceKey('db')
    cache_key: ServiceKey[str] = ServiceKey('cache')
    opt_key: ServiceKey[str] = ServiceKey('metrics')
    derived_key: ServiceKey[str] = ServiceKey('repo')

    events: list[str] = []

    def on_ready(ctx: Context) -> None:
        db = ctx.get(db_key)
        cache = ctx.get(cache_key)
        metrics = ctx.try_get(opt_key)
        events.append(f'mount:{db}:{cache}:{metrics}')
        ctx.provide(derived_key, f'repo({db})')
        ctx.scope.effect(lambda: events.append(f'unmount:{db}:{cache}:{metrics}'))

    inject_scope = app_ctx.inject((db_key, cache_key), on_ready, optional=(opt_key,))
    assert events == []
    assert app_ctx.try_get(derived_key) is None

    app_ctx.provide(db_key, 'pg1')
    await app_ctx.settle()
    assert events == []

    app_ctx.provide(cache_key, 'redis1')
    await app_ctx.settle()
    assert events == ['mount:pg1:redis1:None']
    assert app_ctx.get(derived_key) == 'repo(pg1)'

    # Swap required service -> disposes old activation then re-runs
    app_ctx.provide(db_key, 'pg2')
    await app_ctx.settle()
    assert events == [
        'mount:pg1:redis1:None',
        'unmount:pg1:redis1:None',
        'mount:pg2:redis1:None',
    ]
    assert app_ctx.get(derived_key) == 'repo(pg2)'

    # Provide optional service in a child scope -> re-runs; dispose child -> re-runs without optional
    opt_child = app_ctx.fork_session('opt-holder')
    # Optional mounted on app_ctx directly so app_ctx watcher sees it
    opt_plugin_scope = app_ctx.scope.fork('opt')
    opt_view = app_ctx._derive_plugin_view(scope=opt_plugin_scope, scope_level='plugin')
    opt_view.provide(opt_key, 'prom')
    await app_ctx.settle()
    assert events[-2:] == ['unmount:pg2:redis1:None', 'mount:pg2:redis1:prom']

    await opt_plugin_scope.dispose()
    await app_ctx.settle()
    assert events[-2:] == ['unmount:pg2:redis1:prom', 'mount:pg2:redis1:None']

    # Unmount required service -> disposes active scope and derived service
    provider_scope = app_ctx.scope.fork('temp-cache')
    provider_view = app_ctx._derive_plugin_view(scope=provider_scope, scope_level='plugin')
    provider_view.provide(cache_key, 'redis2')
    await app_ctx.settle()
    assert events[-1] == 'mount:pg2:redis2:None'

    await provider_scope.dispose()
    await app_ctx.settle()
    assert events[-1] == 'unmount:pg2:redis2:None'
    assert app_ctx.try_get(derived_key) is None

    await inject_scope.dispose()
    await opt_child.dispose()


async def test_plugin_lifecycle_sibling_visibility_and_update_rollback(app_ctx: Context) -> None:
    svc_key: ServiceKey[str] = ServiceKey('greeter')
    dep_key: ServiceKey[str] = ServiceKey('prefix')
    log: list[str] = []

    class GreeterPlugin:
        name = 'greeter'
        inject = (dep_key,)
        optional = ()
        config_schema = _Cfg

        async def apply(self, ctx: Context, config: _Cfg) -> None:
            prefix = ctx.get(dep_key)
            ctx.scope.effect(lambda: log.append(f'cleanup:{config.greeting}'))
            if config.fail_on_apply:
                raise RuntimeError('apply failed')
            ctx.provide(svc_key, f'{prefix}:{config.greeting}')
            log.append(f'applied:{prefix}:{config.greeting}')

    class ConsumerPlugin:
        name = 'consumer'
        inject = (svc_key,)
        optional = ()
        config_schema = None

        def apply(self, ctx: Context, config: Any) -> None:
            log.append(f'consumed:{ctx.get(svc_key)}')
            ctx.scope.effect(lambda: log.append('consumer-cleanup'))

    greeter_fork = await app_ctx.plugin(GreeterPlugin(), _Cfg('hello'), entry_id='greeter-main')
    consumer_fork = await app_ctx.plugin(ConsumerPlugin(), None, entry_id='consumer-main')

    # Waiting for dep_key
    assert greeter_fork.active is False
    assert consumer_fork.active is False

    app_ctx.provide(dep_key, 'hi')
    await app_ctx.settle()
    assert greeter_fork.active is True
    assert consumer_fork.active is True
    assert app_ctx.get(svc_key) == 'hi:hello'
    assert log == ['applied:hi:hello', 'consumed:hi:hello']

    # Live update succeeds
    await greeter_fork.update(_Cfg('world'))
    await app_ctx.settle()
    assert greeter_fork.active is True
    assert app_ctx.get(svc_key) == 'hi:world'
    assert 'cleanup:hello' in log
    assert 'applied:hi:world' in log

    # Live update fails at apply() -> rolls back cleanly to 'world'
    with pytest.raises(RuntimeError, match='apply failed'):
        await greeter_fork.update(_Cfg('broken', fail_on_apply=True))
    await app_ctx.settle()
    assert greeter_fork.active is True
    assert greeter_fork.config == _Cfg('world')
    assert app_ctx.get(svc_key) == 'hi:world'
    assert 'cleanup:broken' in log

    await consumer_fork.dispose()
    await greeter_fork.dispose()
    assert app_ctx.try_get(svc_key) is None


async def test_plugin_schema_validation_prevents_partial_mount(app_ctx: Context) -> None:
    svc_key: ServiceKey[int] = ServiceKey('validated')
    calls: list[int] = []

    class ValidatedPlugin:
        name = 'validated'
        inject = ()
        optional = ()
        config_schema = _ModelValidateCfg

        def apply(self, ctx: Context, config: _ModelValidateCfg) -> None:
            calls.append(config.count)
            ctx.provide(svc_key, config.count)

    with pytest.raises(PluginMountError, match='Config validation failed'):
        await app_ctx.plugin(ValidatedPlugin(), {'count': -1})

    fork = await app_ctx.plugin(ValidatedPlugin(), {'count': 3})
    assert app_ctx.get(svc_key) == 3

    # Invalid update fails before tearing down valid mounted state
    with pytest.raises(PluginMountError, match='Config validation failed'):
        await fork.update({'count': -5})

    assert app_ctx.get(svc_key) == 3
    assert calls == [3]


async def test_async_inject_partial_plugin_fail_and_user_plugin_isolation(app_ctx: Context) -> None:
    key_a: ServiceKey[str] = ServiceKey('a')
    key_b: ServiceKey[str] = ServiceKey('b')
    trace: list[str] = []

    async def async_cb(ctx: Context) -> None:
        await asyncio.sleep(0)
        val = ctx.get(key_a)
        trace.append(f'async_mount:{val}')
        ctx.scope.effect(lambda: trace.append(f'async_unmount:{val}'))

    watcher_scope = app_ctx.inject((key_a,), async_cb)
    app_ctx.provide(key_a, 'v1')
    await app_ctx.settle()
    assert trace == ['async_mount:v1']

    await watcher_scope.dispose()
    assert trace == ['async_mount:v1', 'async_unmount:v1']

    # Partial failure inside apply() rolls back registered effects and services in LIFO order
    partial_log: list[str] = []

    class PartialFailPlugin:
        name = 'partial_fail'
        inject = ()
        optional = ()
        config_schema = None

        async def apply(self, ctx: Context, config: Any) -> None:
            ctx.scope.effect(lambda: partial_log.append('e1'))
            ctx.provide(key_b, 'leaked')
            ctx.scope.effect(lambda: partial_log.append('e2'))
            raise RuntimeError('partial failure')

    with pytest.raises(RuntimeError, match='partial failure'):
        await app_ctx.plugin(PartialFailPlugin())

    assert partial_log == ['e2', 'e1']
    assert app_ctx.try_get(key_b) is None

    # User-level plugin isolation (services + middleware)
    user_a = app_ctx.fork_user(_Principal('alice'))
    user_b = app_ctx.fork_user(_Principal('bob'))

    class UserPolicyPlugin:
        name = 'user_policy'
        inject = ()
        optional = ()
        config_schema = None

        def apply(self, ctx: Context, config: Any) -> None:
            ctx.provide(key_b, 'alice-only')

            async def mw(val: str, nxt: Any) -> str:
                return await nxt(f'alice:{val}')

            ctx.events.on('step', mw)

    await user_a.plugin(UserPolicyPlugin())
    run_a = user_a.fork_session('s1').fork_run('r1')
    run_b = user_b.fork_session('s2').fork_run('r2')

    assert run_a.get(key_b) == 'alice-only'
    assert run_b.try_get(key_b) is None
    assert await run_a.events.waterfall('step', 'x', lambda v: v) == 'alice:x'
    assert await run_b.events.waterfall('step', 'x', lambda v: v) == 'x'

