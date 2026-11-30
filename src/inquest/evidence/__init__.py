"""Evidence implementation. Owned by component C04.

Evidence requests plus profile grants in, qualified rows out. Wave C wires
live C05/C06 adapters behind the gateway port; this slice defines the
contract with an in-memory implementation and fakes.
"""

from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.fanout import (
    FannedOutEvidenceGateway,
    GatewayProviders,
    build_fanned_out_gateway,
)
from inquest.evidence.gateway import EvidenceGatewayPort, InMemoryEvidenceGateway
from inquest.evidence.model import (
    CompletenessKind,
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    FamilyCompleteness,
    LimitationCode,
    MissedSource,
    MissReasonCode,
    sanitize_snippet,
)
from inquest.evidence.selector import DEFAULT_ORDER, select_sources
from inquest.evidence.services import build_evidence_gateway_services

__all__ = [
    "DEFAULT_ORDER",
    "EvidenceGatewayConfig",
    "EvidenceGatewayPort",
    "EvidenceRequest",
    "EvidenceResult",
    "EvidenceRow",
    "EvidenceSource",
    "CompletenessKind",
    "FamilyCompleteness",
    "LimitationCode",
    "MissReasonCode",
    "FannedOutEvidenceGateway",
    "GatewayProviders",
    "InMemoryEvidenceGateway",
    "MissedSource",
    "sanitize_snippet",
    "build_evidence_gateway_services",
    "build_fanned_out_gateway",
    "select_sources",
]
