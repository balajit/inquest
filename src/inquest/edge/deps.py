"""Edge dependency bundle. Ports only, no concrete classes named."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from fastapi import Request

from inquest.code_intel.search import CodeSearchPort
from inquest.evidence.gateway import EvidenceGatewayPort
from inquest.profiles.grants import GrantPort
from inquest.routing.model import DatasourceSignalsPort
from inquest.runtime.db import DatabaseCatalogPort, TableFailureStorePort
from inquest.runtime.logs import LogSearchPort
from inquest.runtime.signals import SignalsPublisher


@runtime_checkable
class DatasourceErasurePort(Protocol):
    """One-transaction datasource teardown. Counts per table, all committed."""

    async def aerase(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
        """Remove snapshot, signals, and samples. Absent rows count zero, never error."""
        ...


@dataclass(frozen=True)
class EdgeServices:
    """One assembled dependency set. Built once per app variant."""

    code_search: CodeSearchPort
    log_search: LogSearchPort
    catalog: DatabaseCatalogPort
    evidence: EvidenceGatewayPort
    checkout_root: Path
    signals: SignalsPublisher | None = None
    erasure: DatasourceErasurePort | None = None
    datasource_signals: DatasourceSignalsPort | None = None
    grants: GrantPort | None = None
    failures: TableFailureStorePort | None = None


def require_services(request: Request) -> EdgeServices:
    """Pull the bundle off app state. Fails closed on miswiring."""
    services = request.app.state.services
    assert isinstance(services, EdgeServices)
    return services
