"""In-memory CachePort fake for contract tests. TTL enforced, no I/O."""

from __future__ import annotations

import time


class InMemoryCache:
    """Dict-backed cache with monotonic expiry. Test-only."""

    def __init__(self, now: float | None = None) -> None:
        self._store: dict[str, tuple[bytes, float]] = {}
        self._now = now

    def _clock(self) -> float:
        return self._now if self._now is not None else time.monotonic()

    def advance(self, seconds: float) -> None:
        """Move the fake clock forward. Frozen time unless advanced."""
        base = self._clock()
        self._now = base + seconds

    async def get(self, key: str) -> bytes | None:
        """Return unexpired bytes or None."""
        found = self._store.get(key)
        if found is None:
            return None
        value, expires_at = found
        if self._clock() >= expires_at:
            del self._store[key]
            return None
        return value

    async def set(self, key: str, value: bytes, ttl_s: float) -> None:
        """Store bytes expiring ttl_s seconds from now."""
        self._store[key] = (value, self._clock() + ttl_s)

    async def delete(self, key: str) -> None:
        """Drop the key silently."""
        self._store.pop(key, None)
