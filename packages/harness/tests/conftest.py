"""Shared pytest fixtures for harness tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from harness.kernel import Context


@pytest.fixture
async def app_ctx() -> AsyncIterator[Context]:
    """Provide a fresh root Context and dispose it after the test."""
    ctx = Context.root('test-app')
    try:
        yield ctx
    finally:
        await ctx.dispose()
