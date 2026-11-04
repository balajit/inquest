"""Evidence gateway port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from inquest.evidence.gateway import InMemoryEvidenceGateway
from inquest.evidence.model import (
    EvidenceGatewayPort,
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
)


class ScriptedEvidence:
    """Gateway port fake preloaded with rows. Storage delegates to the service."""

    def __init__(self, *rows: EvidenceRow) -> None:
        from tests.doubles import AllowAllGrants

        self._service = InMemoryEvidenceGateway(AllowAllGrants(), rows=rows)

    def preload(self, row: EvidenceRow) -> None:
        """Stage one row."""
        self._service.preload(row)

    async def retrieve(self, request: EvidenceRequest) -> EvidenceResult:
        """Filter exactly like the service."""
        return await self._service.retrieve(request)


def assert_evidence_port_contract(make: Callable[[], EvidenceGatewayPort]) -> None:
    """Shared gateway port shape: missing scope reads empty, writes round-trip."""

    async def _check() -> None:
        from inquest.evidence.model import EvidenceRequest, EvidenceRow, EvidenceSource

        port = make()
        assert isinstance(port, EvidenceGatewayPort)
        empty = await port.retrieve(EvidenceRequest(tenant_id="t"))
        assert empty.entries == () and empty.total == 0
        stored = EvidenceRow(
            tenant_id="t",
            source=EvidenceSource.CODE,
            datasource_id="shop",
            ref="shop.py",
            snippet="checkout failed",
            score=1.0,
        )
        preload = getattr(port, "preload", None)
        if callable(preload):
            preload(stored)
            found = await port.retrieve(EvidenceRequest(tenant_id="t"))
            assert [row.ref for row in found.entries] == ["shop.py"]
            assert found.total == 1
            other = await port.retrieve(EvidenceRequest(tenant_id="other"))
            assert other.entries == () and other.total == 0

    asyncio.run(_check())


__all__ = ["ScriptedEvidence", "assert_evidence_port_contract"]
