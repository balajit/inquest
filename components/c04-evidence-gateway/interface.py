"""C04 ports. One port lands per build step; the gateway lands first."""

from inquest.evidence.fanout import (
    FannedOutEvidenceGateway,
    GatewayProviders,
    build_fanned_out_gateway,
)
from inquest.evidence.gateway import EvidenceGatewayPort, InMemoryEvidenceGateway
from inquest.evidence.model import (
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    MissedSource,
)
from inquest.evidence.selector import DEFAULT_ORDER, select_sources

__all__ = [
    "DEFAULT_ORDER",
    "EvidenceGatewayPort",
    "EvidenceRequest",
    "EvidenceResult",
    "EvidenceRow",
    "EvidenceSource",
    "FannedOutEvidenceGateway",
    "GatewayProviders",
    "InMemoryEvidenceGateway",
    "MissedSource",
    "build_fanned_out_gateway",
    "select_sources",
]
