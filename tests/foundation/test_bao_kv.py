"""Unit tests for the OpenBao KV client. Transport faked; no network."""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from inquest.foundation.secrets.bao import (
    BaoAuthFailed,
    BaoConfig,
    BaoKvClient,
    BaoNotConfigured,
    BaoUnavailable,
)

_TEST_TOKEN = "test-token"


def _config(**overrides: object) -> BaoConfig:
    """Configured client target unless overridden."""
    base: dict[str, object] = {
        "addr": "http://127.0.0.1:5772",
        "token": SecretStr(_TEST_TOKEN),
    }
    base.update(overrides)
    return BaoConfig(**base)  # type: ignore[arg-type]


def _client(handler: object, config: BaoConfig | None = None) -> BaoKvClient:
    """Client over a faked transport. Handler may assert on the request."""
    transport = httpx.MockTransport(handler)  # type: ignore[arg-type]
    return BaoKvClient(httpx.AsyncClient(transport=transport), config or _config())


def test_config_defaults_unconfigured() -> None:
    """No addr and no token out of the box; nothing to leak."""
    config = BaoConfig()
    assert config.addr == ""
    assert config.token is None
    assert config.mount == "secret"
    assert not config.configured


def test_configured_needs_addr_and_blank_free_token() -> None:
    """Blank addr or blank token both read unconfigured."""
    assert _config().configured
    assert not _config(addr="   ").configured
    assert not _config(token=SecretStr("   ")).configured
    assert not BaoConfig(addr="http://127.0.0.1:5772").configured


@pytest.mark.asyncio
async def test_put_writes_versioned_envelope_with_token() -> None:
    """PUT hits the data endpoint with the versioned envelope and token header."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["token"] = request.headers.get("X-Vault-Token")
        return httpx.Response(200, json={"data": {"created_time": "now", "version": 1}})

    await _client(handler).put_secret("tenant/t/datasource/db", {"dsn": "postgres://u@h/db"})
    assert seen["method"] == "PUT"
    assert seen["path"] == "/v1/secret/data/tenant/t/datasource/db"
    assert seen["token"] == _TEST_TOKEN


@pytest.mark.asyncio
async def test_get_hit_returns_string_map() -> None:
    """GET unwraps the nested KV v2 envelope."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(
            200, json={"data": {"data": {"dsn": "postgres://u@h/db"}, "metadata": {}}}
        )

    found = await _client(handler).get_secret("tenant/t/datasource/db")
    assert found == {"dsn": "postgres://u@h/db"}


@pytest.mark.asyncio
async def test_get_absence_is_none_not_error() -> None:
    """404 on read means never written, not a failure."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"errors": ["no value found"]})

    assert await _client(handler).get_secret("tenant/t/datasource/nope") is None


@pytest.mark.asyncio
async def test_get_wrong_shape_fails_closed() -> None:
    """Non-string values or missing envelopes never reach callers."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"data": {"dsn": 42}}})

    with pytest.raises(BaoUnavailable):
        await _client(handler).get_secret("tenant/t/datasource/db")


@pytest.mark.asyncio
async def test_auth_failure_is_typed() -> None:
    """401/403 map to auth failure on every operation, never retried upstream."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"errors": ["permission denied"]})

    client = _client(handler)
    with pytest.raises(BaoAuthFailed):
        await client.get_secret("tenant/t/datasource/db")
    with pytest.raises(BaoAuthFailed):
        await client.put_secret("tenant/t/datasource/db", {"dsn": "x"})
    with pytest.raises(BaoAuthFailed):
        await client.delete_secret("tenant/t/datasource/db")


@pytest.mark.asyncio
async def test_transport_failures_are_unavailable() -> None:
    """Connect errors and timeouts map to unavailable, never auth."""

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def stalled(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("stalled")

    with pytest.raises(BaoUnavailable):
        await _client(refused).get_secret("tenant/t/datasource/db")
    with pytest.raises(BaoUnavailable):
        await _client(stalled).put_secret("tenant/t/datasource/db", {"dsn": "x"})


@pytest.mark.asyncio
async def test_unconfigured_client_never_touches_transport() -> None:
    """Missing addr/token fails before any I/O."""

    def loud(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request must be sent")

    client = _client(loud, BaoConfig())
    with pytest.raises(BaoNotConfigured):
        await client.get_secret("tenant/t/datasource/db")
    with pytest.raises(BaoNotConfigured):
        await client.put_secret("tenant/t/datasource/db", {"dsn": "x"})
    with pytest.raises(BaoNotConfigured):
        await client.delete_secret("tenant/t/datasource/db")


@pytest.mark.asyncio
async def test_delete_is_idempotent() -> None:
    """200 and 404 both mean gone."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.method == "DELETE"
        return httpx.Response(200 if len(calls) == 1 else 404, json={})

    client = _client(handler)
    await client.delete_secret("tenant/t/datasource/db")
    await client.delete_secret("tenant/t/datasource/db")
    assert calls == [
        "/v1/secret/metadata/tenant/t/datasource/db",
        "/v1/secret/metadata/tenant/t/datasource/db",
    ]
