"""Seam. Backends implement this; components depend only on this."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CachePort(Protocol):
    """Dumb bytes in, bytes out. Tenant scoping is in the key, not the backend."""

    async def get(self, key: str) -> bytes | None:
        """Return the stored bytes or None on absence or expiry."""
        ...

    async def set(self, key: str, value: bytes, ttl_s: float) -> None:
        """Store the bytes for ttl_s seconds."""
        ...

    async def delete(self, key: str) -> None:
        """Drop the key. Absence is not an error."""
        ...
