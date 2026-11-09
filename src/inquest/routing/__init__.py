"""RepoGuidingAgent: starting-service routing, deterministic core plus LLM judge."""

from inquest.routing.model import (
    DatasourceRouteSignals,
    RepoEntry,
    RepoGuidingAgentPort,
    RepoInventoryError,
    RepoInventoryPort,
    RoutingDecision,
    RoutingReference,
    RoutingRequest,
    RoutingResult,
    RoutingStrategy,
    ScopeHint,
)
from inquest.routing.prompt import render_routing_prompt
from inquest.routing.rank import rank_services
from inquest.routing.services import (
    RepoGuidingAgent,
    build_repo_guiding_agent,
    inventory_digest,
)

__all__ = [
    "DatasourceRouteSignals",
    "RepoEntry",
    "RepoGuidingAgent",
    "RepoGuidingAgentPort",
    "RepoInventoryError",
    "RepoInventoryPort",
    "RoutingDecision",
    "RoutingReference",
    "RoutingRequest",
    "RoutingResult",
    "RoutingStrategy",
    "ScopeHint",
    "build_repo_guiding_agent",
    "inventory_digest",
    "rank_services",
    "render_routing_prompt",
]
