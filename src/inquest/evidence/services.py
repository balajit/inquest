"""Evidence service builders. One builder per component; services grow per step."""

from __future__ import annotations

from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.gateway import EvidenceGatewayPort, InMemoryEvidenceGateway
from inquest.foundation.decoration import budgeted
from inquest.foundation.decoration.interface import LedgerPort
from inquest.foundation.logging import get_logger
from inquest.profiles.grants import GrantPort

logger = get_logger(__name__)


def build_evidence_gateway_services(
    grants: GrantPort,
    config: EvidenceGatewayConfig | None = None,
    ledger: LedgerPort | None = None,
) -> tuple[EvidenceGatewayPort]:
    """Build the gateway services. In-memory rows; no live provider calls yet."""
    logger.info("evidence gateway services built services=gateway")
    service = InMemoryEvidenceGateway(grants, config or EvidenceGatewayConfig())
    if ledger is None:
        return (service,)
    service.retrieve = budgeted(ledger, operation="evidence.retrieve")(service.retrieve)  # type: ignore[assignment]
    return (service,)
