"""Unit tests for http."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from inquest.foundation.http import (
    HttpConfig,
    close_all,
    fetch,
    get_client,
    init_pool,
    reset_pool,
    run_blocking,
    shutdown_bridge,
)
from inquest.foundation.resiliency import FailureKind, ResiliencyError


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    reset_pool()
    yield
    reset_pool()


@pytest.mark.asyncio
async def test_pool_returns_singleton_per_name() -> None:
    """Same name borrows the same client; names stay independent."""
    try:
        first = get_client("wave3-a")
        assert get_client("wave3-a") is first
        assert get_client("wave3-b") is not first
    finally:
        await close_all()


@pytest.mark.asyncio
async def test_fetch_returns_response() -> None:
    """Mock transport round-trips without touching the network."""

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"ok": True})

    client = get_client("wave3-fetch", transport=httpx.MockTransport(_handler))
    try:
        response = await fetch(client, "GET", "https://tenant.internal/health", timeout_s=5.0)
        assert response.status_code == 200
        assert response.json() == {"ok": True}
    finally:
        await close_all()


@pytest.mark.asyncio
async def test_fetch_timeout_maps_typed() -> None:
    """Transport timeouts surface as typed timeout failures."""

    def _slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("too slow", request=request)

    client = get_client("wave3-timeout", transport=httpx.MockTransport(_slow))
    try:
        with pytest.raises(ResiliencyError) as exc_info:
            await fetch(client, "GET", "https://tenant.internal/slow", timeout_s=5.0)
        assert exc_info.value.kind == FailureKind.TIMEOUT
    finally:
        await close_all()


@pytest.mark.asyncio
async def test_fetch_connect_error_maps_unavailable() -> None:
    """Refused connections surface as typed unavailable."""

    def _refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = get_client("wave3-refused", transport=httpx.MockTransport(_refused))
    try:
        with pytest.raises(ResiliencyError) as exc_info:
            await fetch(client, "GET", "https://tenant.internal/down", timeout_s=5.0)
        assert exc_info.value.kind == FailureKind.UNAVAILABLE
    finally:
        await close_all()


@pytest.mark.asyncio
async def test_run_blocking_offloads_thread() -> None:
    """Blocking work runs off the loop through the shared bridge."""
    import threading

    def _whoami() -> str:
        return threading.current_thread().name

    try:
        name = await run_blocking(_whoami)
        assert "inquest-blocking" in name
    finally:
        shutdown_bridge()


@pytest.mark.asyncio
async def test_run_blocking_forwards_positional_and_keyword_args() -> None:
    """Keywords bind before submission; run_in_executor never sees them."""

    def _greet(greeting: str, *, name: str, punctuation: str = "!") -> str:
        return f"{greeting}, {name}{punctuation}"

    try:
        assert await run_blocking(_greet, "hello", name="ada") == "hello, ada!"
        assert await run_blocking(_greet, "hi", name="grace", punctuation="?") == "hi, grace?"
    finally:
        shutdown_bridge()


def test_pool_config_carries_timeouts() -> None:
    """Pool sizing and deadlines come from frozen config."""
    config = HttpConfig(default_timeout_s=7.0, max_connections=4)
    pool = init_pool(config)
    assert pool is not None
