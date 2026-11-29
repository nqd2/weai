"""Regression tests for PostgreSQL pool keepalives and transient disconnect recovery."""

from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import OperationalError

from weai.internal.db import _postgres_connect_args
from weai.model_routing.tier_service import DispatchContext, TierRepository


def test_postgres_connect_args_enables_keepalives_and_respects_url_overrides():
    assert _postgres_connect_args('sqlite:///./local.db') == {}
    assert _postgres_connect_args('mysql://user:pass@localhost/db') == {}

    default_args = _postgres_connect_args('postgresql+psycopg://user:pass@127.0.0.1:5433/minihermes')
    assert default_args == {
        'keepalives': 1,
        'keepalives_idle': 30,
        'keepalives_interval': 10,
        'keepalives_count': 3,
    }

    overridden = _postgres_connect_args(
        'postgresql+psycopg://user:pass@127.0.0.1:5433/minihermes?keepalives_idle=60&keepalives=0'
    )
    assert overridden == {
        'keepalives_interval': 10,
        'keepalives_count': 3,
    }


def _sample_dispatch_context() -> DispatchContext:
    return DispatchContext(
        dispatch_key='dispatch-reconnect-test',
        user_id='user-1',
        group_id='agent-runtime-free',
        model_id='google/gemma-4-31b-it:free',
        connection_id='conn-1',
        run_id='run-1',
        free_account='openrouter',
        free_user_daily_limit=10,
        free_account_minute_limit=20,
        free_account_daily_limit=100,
    )


@pytest.mark.asyncio
async def test_begin_dispatch_retries_once_after_connection_invalidation():
    repo = TierRepository()
    attempts = 0

    async def fake_once(context, fingerprint, now):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError(
                None,
                None,
                Exception('server closed the connection unexpectedly'),
                connection_invalidated=True,
            )

    repo._begin_dispatch_once = fake_once  # type: ignore[method-assign]

    await repo.begin_dispatch(_sample_dispatch_context(), 'fp-1', datetime.now(timezone.utc))
    assert attempts == 2


@pytest.mark.asyncio
async def test_begin_dispatch_does_not_retry_non_disconnect_operational_error():
    repo = TierRepository()
    attempts = 0

    async def fake_once(context, fingerprint, now):
        nonlocal attempts
        attempts += 1
        raise OperationalError(
            'SELECT 1',
            {},
            Exception('deadlock detected'),
            connection_invalidated=False,
        )

    repo._begin_dispatch_once = fake_once  # type: ignore[method-assign]

    with pytest.raises(OperationalError):
        await repo.begin_dispatch(_sample_dispatch_context(), 'fp-1', datetime.now(timezone.utc))
    assert attempts == 1
