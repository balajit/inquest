"""TEST-ONLY agent route. Unauthenticated shortcut for provider wiring checks.

Not part of the product surface: no session, no membership, no grants.
Every call logs a loud warning so an exposed instance is visible. Do not
add product behavior here; do not expose this router outside dev/test.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from inquest.edge.operator_deps import require_operator_services
from inquest.foundation.llm.config import LlmConfig
from inquest.foundation.llm.core.factory import build_llm_client_for
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.registry.model import RepositoryDetails
from inquest.registry.services import to_repo_entry
from inquest.routing.model import RepoEntry, RepoInventoryError, RoutingRequest, RoutingResult
from inquest.routing.services import build_repo_guiding_agent

logger = get_logger(__name__)

router = APIRouter()


class AgentRouteRequest(BaseModel):
    """One test ask. Tenant plus a focus question, nothing else persists."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    query: str = Field(default="", description="Turn focus text for name overlap.")
    kind: str = Field(default="", description="Investigation kind token; empty unknown.")
    frame_id: str = Field(
        default="agent-chat", min_length=1, description="Opaque frame id for the run."
    )


class _RegistryInventory:
    """Read-only inventory over captured registry rows. Writes refuse."""

    def __init__(self, rows: tuple[RepositoryDetails, ...]) -> None:
        self._rows = rows

    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Project captured rows to router entries, tenant-scoped by the caller."""
        _ = tenant_id
        return tuple(to_repo_entry(row) for row in self._rows)

    async def add_or_update(self, tenant_id: str, entry: RepoEntry) -> None:
        """Refuse: the test surface never writes the inventory."""
        raise RepoInventoryError("agent test route is read-only")

    async def remove(self, tenant_id: str, repo_root: str) -> None:
        """Refuse: the test surface never writes the inventory."""
        raise RepoInventoryError("agent test route is read-only")


def _llm_client(request: Request) -> LlmCompletionPort:
    """Test double when the app state carries one, else the routing instance."""
    override: LlmCompletionPort | None = getattr(request.app.state, "llm_client", None)
    if override is not None:
        return override
    return build_llm_client_for(LlmConfig.from_env(), "routing")


@router.post("/v1/agent/route", response_model=RoutingResult)
@traced("edge.agent.route")
@timed("edge.agent.route")
async def agent_route(request: Request, body: AgentRouteRequest) -> RoutingResult:
    """Run the routing judge once over one tenant's captured rows. TEST-ONLY.

    No auth, no persistence, no investigation: the request carries the
    tenant and the question, the judge reads the registry plus its graph
    tools, and the ranked hints come back. Unconfigured LLM fails closed
    with kind not_configured; empty inventory routes blind and deterministic.
    """
    logger.warning(
        "agent test route called tenant_id=%s frame_id=%s (unauthenticated test surface)",
        body.tenant_id,
        body.frame_id,
    )
    logger.debug(
        "agent test route requested tenant_id=%s frame_id=%s query_chars=%d",
        body.tenant_id,
        body.frame_id,
        len(body.query),
    )
    services = require_operator_services(request)
    rows = await services.registry.list_for_tenant(body.tenant_id)
    agent = build_repo_guiding_agent(
        _RegistryInventory(tuple(rows)),
        _llm_client(request),
        registry_details=tuple(rows),
    )
    result = await agent.route(
        RoutingRequest(
            tenant_id=body.tenant_id,
            frame_id=body.frame_id,
            kind=body.kind,
            query=body.query,
        )
    )
    logger.info(
        "agent test route completed tenant_id=%s frame_id=%s hints=%d strategy=%s",
        body.tenant_id,
        body.frame_id,
        len(result.hints),
        result.strategy,
    )
    return result


__all__ = ["AgentRouteRequest", "router"]
