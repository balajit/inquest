"""Log search port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC

from inquest.runtime.logs import (
    InMemoryLogSearchService,
    LogHit,
    LogSearchPort,
    LogSearchRequest,
    LogSearchResult,
)


class ScriptedLogSearch:
    """LogSearchPort fake preloaded with hits. Storage delegates to the service."""

    def __init__(self, *hits: LogHit) -> None:
        self._service = InMemoryLogSearchService(hits=list(hits))

    def preload(self, hit: LogHit) -> None:
        """Stage one hit."""
        self._service.preload(hit)

    async def search(self, request: LogSearchRequest) -> LogSearchResult:
        """Filter exactly like the service."""
        return await self._service.search(request)


def assert_log_search_port_contract(make: Callable[[], LogSearchPort]) -> None:
    """Shared LogSearchPort shape: missing scope reads empty, writes round-trip."""
    import asyncio

    async def _check() -> None:
        from datetime import datetime

        from inquest.runtime.logs import LogHit, LogSearchRequest

        port = make()
        assert isinstance(port, LogSearchPort)
        empty = await port.search(LogSearchRequest(tenant_id="t", index="app"))
        assert empty.hits == [] and empty.total == 0
        stored = LogHit(
            id="1",
            index="app",
            timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            message="checkout failed",
            tenant_id="t",
            fields={},
        )
        preload = getattr(port, "preload", None)
        if callable(preload):
            preload(stored)
            found = await port.search(LogSearchRequest(tenant_id="t", index="app"))
            assert [hit.id for hit in found.hits] == ["1"]
            assert found.total == 1
            other = await port.search(LogSearchRequest(tenant_id="other", index="app"))
            assert other.hits == [] and other.total == 0

    asyncio.run(_check())


__all__ = ["ScriptedLogSearch", "assert_log_search_port_contract"]
