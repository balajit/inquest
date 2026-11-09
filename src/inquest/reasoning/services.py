"""Reasoning service builders. Composition root wiring lives here."""

from __future__ import annotations

from inquest.evidence.model import EvidenceGatewayPort
from inquest.foundation.logging import get_logger
from inquest.profiles.model import ProfilePort
from inquest.reasoning.compiler import ContextCompilerService
from inquest.reasoning.config import ReasoningConfig
from inquest.reasoning.loop import TurnLoopService
from inquest.reasoning.model import MemoryPort, ProviderPort
from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
from inquest.routing.model import DatasourceSignalsPort, RepoGuidingAgentPort
from inquest.routing.persistence.stores import DbRoutingDecisionStore

logger = get_logger(__name__)


def build_reasoning_services() -> ContextCompilerService:
    """Build the compiler service. The loop builder wires the rest."""
    logger.info("reasoning services built services=context-compiler")
    return ContextCompilerService()


def build_turn_loop_services(
    provider: ProviderPort,
    memory: MemoryPort,
    evidence: EvidenceGatewayPort,
    profiles: ProfilePort,
    turns: DbTurnStore,
    claims: DbClaimStore,
    config: ReasoningConfig | None = None,
    router: RepoGuidingAgentPort | None = None,
    routing_control: RepoGuidingAgentPort | None = None,
    routing_decisions: DbRoutingDecisionStore | None = None,
    signals: DatasourceSignalsPort | None = None,
) -> TurnLoopService:
    """Build the turn loop over live ports and DB-backed stores."""
    service = TurnLoopService(
        provider=provider,
        compiler=ContextCompilerService(),
        memory=memory,
        evidence=evidence,
        profiles=profiles,
        turns=turns,
        claims=claims,
        config=config or ReasoningConfig(),
        router=router,
        routing_control=routing_control,
        routing_decisions=routing_decisions,
        signals=signals,
    )
    logger.info("reasoning services built services=turn-loop,context-compiler")
    return service


__all__ = ["build_reasoning_services", "build_turn_loop_services"]
