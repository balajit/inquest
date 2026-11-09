"""Edge dependency bundle. Ports only, no concrete classes named."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi import Request

from inquest.code_intel.search import CodeSearchPort
from inquest.evidence.gateway import EvidenceGatewayPort
from inquest.runtime.db import DatabaseCatalogPort
from inquest.runtime.logs import LogSearchPort
from inquest.runtime.signals import SignalsPublisher


@dataclass(frozen=True)
class EdgeServices:
    """One assembled dependency set. Built once per app variant."""

    code_search: CodeSearchPort
    log_search: LogSearchPort
    catalog: DatabaseCatalogPort
    evidence: EvidenceGatewayPort
    checkout_root: Path
    signals: SignalsPublisher | None = None


def require_services(request: Request) -> EdgeServices:
    """Pull the bundle off app state. Fails closed on miswiring."""
    services = request.app.state.services
    assert isinstance(services, EdgeServices)
    return services
