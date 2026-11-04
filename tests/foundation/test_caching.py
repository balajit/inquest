"""Unit tests for the cache port and its tests-only fake."""

from __future__ import annotations

import pytest

from inquest.foundation.caching import CacheConfig, CachePort, cache_key
from tests.doubles.fake_cache import InMemoryCache


def test_cache_key_embeds_tenant_first() -> None:
    """Keys are tenant:boundary:fingerprint, always."""
    assert cache_key("t-1", "code.parse", "rev-abc") == "t-1:code.parse:rev-abc"


def test_cache_key_rejects_empty_or_coloned_segments() -> None:
    """Empty or colon-bearing segments are refused, never coerced."""
    with pytest.raises(ValueError):
        cache_key("", "b", "f")
    with pytest.raises(ValueError):
        cache_key("t", "b:c", "f")
    with pytest.raises(ValueError):
        cache_key("t", "b", "")


def test_fake_implements_port() -> None:
    """The tests-only fake satisfies the runtime-checkable port."""
    assert isinstance(InMemoryCache(), CachePort)


@pytest.mark.asyncio
async def test_fake_round_trip_and_delete() -> None:
    """Set bytes read back; delete drops silently, twice."""
    cache = InMemoryCache(now=1000.0)
    assert await cache.get("t:b:f") is None
    await cache.set("t:b:f", b"parsed", ttl_s=60.0)
    assert await cache.get("t:b:f") == b"parsed"
    await cache.delete("t:b:f")
    await cache.delete("t:b:f")
    assert await cache.get("t:b:f") is None


@pytest.mark.asyncio
async def test_fake_expires_on_ttl() -> None:
    """Expired entries read as misses."""
    cache = InMemoryCache(now=1000.0)
    await cache.set("t:b:f", b"v", ttl_s=60.0)
    assert await cache.get("t:b:f") == b"v"
    cache.advance(61.0)
    assert await cache.get("t:b:f") is None


def test_config_defaults() -> None:
    """TTL defaults exist; boundaries still name their own trigger."""
    config = CacheConfig()
    assert config.default_ttl_s == 300.0
    assert config.negative_ttl_s == 30.0
