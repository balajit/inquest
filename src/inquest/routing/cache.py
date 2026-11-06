"""Route-map cache. Tenant-scoped reads over precomputed artifacts, never rebuilds."""

from __future__ import annotations

import time
from typing import Protocol, runtime_checkable

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.registry.route_map import RouteMap

logger = get_logger(__name__)

_DEFAULT_TTL_S = 300.0
"""Negative-absence TTL is short; presence TTL is explicit per put."""


@runtime_checkable
class RouteMapCachePort(Protocol):
    """Serve cached route maps. Misses are absence, never extraction."""

    async def get(self, tenant_id: str) -> RouteMap | None:
        """Return the cached map or None on absence or expiry."""
        ...

    async def put(self, tenant_id: str, route_map: RouteMap, ttl_s: float = _DEFAULT_TTL_S) -> None:
        """Store one tenant map for ttl_s seconds."""
        ...


class InMemoryRouteMapCache:
    """Process-local map cache. Tenant key, explicit TTL, janitor on read."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[RouteMap, float]] = {}

    @traced("routing.cache.get")
    @timed("routing.cache.get")
    async def get(self, tenant_id: str) -> RouteMap | None:
        """Return the cached map or None on absence or expiry."""
        logger.debug("route-map cache lookup tenant_id=%s", tenant_id)
        row = self._rows.get(tenant_id)
        if row is None:
            logger.debug("route-map cache miss tenant_id=%s", tenant_id)
            return None
        route_map, expires_at = row
        if expires_at <= time.monotonic():
            del self._rows[tenant_id]
            logger.debug("route-map cache expired tenant_id=%s", tenant_id)
            return None
        logger.info(
            "route-map cache hit tenant_id=%s nodes=%d edges=%d",
            tenant_id,
            len(route_map.nodes),
            len(route_map.edges),
        )
        return route_map

    @traced("routing.cache.put")
    @timed("routing.cache.put")
    async def put(self, tenant_id: str, route_map: RouteMap, ttl_s: float = _DEFAULT_TTL_S) -> None:
        """Store one tenant map for ttl_s seconds."""
        logger.debug(
            "route-map cache store tenant_id=%s nodes=%d",
            tenant_id,
            len(route_map.nodes),
        )
        self._rows[tenant_id] = (route_map, time.monotonic() + ttl_s)
        logger.info(
            "route-map cache stored tenant_id=%s nodes=%d edges=%d",
            tenant_id,
            len(route_map.nodes),
            len(route_map.edges),
        )


__all__ = ["InMemoryRouteMapCache", "RouteMapCachePort"]
