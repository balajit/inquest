"""Routing values. Frozen; requests and results never shared across ports.

Plain strings throughout: routing consumes frame data by value and never
imports intake, which would close a reasoning→routing→intake→reasoning cycle.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class RoutingReference(BaseModel):
    """One frame reference as plain data. Kinds are tokens, never an enum import."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(min_length=1, description="Reference kind token.")
    value: str = Field(min_length=1, description="UUID, grounded name, or extracted term.")


class RepoEntry(BaseModel):
    """One inventory row. Frozen, operator-supplied, hash-versioned."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(min_length=1, description="Checkout anchor.")
    kind: Literal["service", "library"] = Field(
        default="library", description="Library unless a hosted service is proven."
    )
    service_names: tuple[str, ...] = Field(
        default=(), description="Services hosted here; empty is proven-empty, never missing."
    )
    provides: tuple[str, ...] = Field(
        default=(), description="Library coordinates (group:artifact, npm name, module path)."
    )
    datasource_ids: tuple[str, ...] = Field(
        default=(), description="Gateway scope keys for those services; empty is proven-empty."
    )
    owns: tuple[str, ...] = Field(
        default=(), description="Owned nouns: tables, queues, API prefixes."
    )
    exposed_paths: tuple[str, ...] = Field(
        default=(), description="Served route templates; functionality signal."
    )
    aliases: tuple[str, ...] = Field(
        default=(), description="Deprecated, ignored by routing; kept for reads only."
    )
    summary: str = Field(default="", description="What the repo does, max 50 words.")
    responsibilities: str = Field(
        default="", description="What the repo owns operationally, curated text."
    )
    workflows: str = Field(
        default="", description="Key transactional flows the repo handles, curated text."
    )


class RepoHint(BaseModel):
    """One ranked repo. The loop resolves repo_root to gateway datasource_ids."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(min_length=1, description="Ranked repo anchor.")
    rank: int = Field(ge=1, description="1-based position in this answer.")
    reason: str = Field(min_length=1, description="Which signals fired, in one line.")


class ScopeHint(BaseModel):
    """One ranked candidate. Gateway consumes datasource_id plus rank order."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Gateway scope key.")
    rank: int = Field(ge=1, description="1-based position in this answer.")
    reason: str = Field(min_length=1, description="Which signals fired, in one line.")


LiveDataStatus = Literal[
    "available_with_data",
    "available_empty",
    "unavailable",
    "not_configured",
    "fallback-stale",
    "partial",
    "stale_revision",
    "unsupported",
]
"""Closed availability vocabulary; unavailable is never represented as empty.

``partial`` marks a joined read where some rows are usable but a
contributing source failed. ``stale_revision`` marks an artifact rejected
because its pinned digests do not match the context version in use.
``unsupported`` marks a read the provider cannot perform at all (for
example an unindexed language), distinct from a read that ran and found
nothing.
"""


class DatasourceRouteSignals(BaseModel):
    """Live per-datasource signals for consult ordering. Advisory only.

    Verified datasources order first — a proven connection owns the consult
    order — and hot datasources break ties within equal standing. Unverified
    or cold datasources are ordered around, never dropped: grants stay
    enforced per operation at the gateway, and a cold table is consulted
    later, never excluded.
    """

    model_config = ConfigDict(frozen=True)

    verified: bool = Field(default=False, description="Probe-proven connection.")
    hot: bool = Field(default=False, description="Folded activity says write-hot.")


class LiveDataRead(BaseModel):
    """Availability envelope for one optional live routing source."""

    model_config = ConfigDict(frozen=True)

    status: LiveDataStatus = Field(description="Whether the source was read.")
    detail: str = Field(default="", max_length=128, description="Bounded diagnostic reason.")
    provenance: str = Field(default="", max_length=32, description="Bounded source label.")
    age_seconds: int | None = Field(default=None, ge=0, description="Bounded observed age.")


RoutingStrategy = Literal["llm", "deterministic"]
"""Which engine produced a routing answer. One table holds both; this tells them apart."""

RoutingOutcome = Literal[
    "ranked",
    "no_match",
    "unparseable",
    "unsupported_provider",
    "budget_exhausted",
    "unavailable",
]
"""Closed terminal vocabulary for routing decisions."""


class RoutingRequest(BaseModel):
    """One routing ask. Frame data by value; the loop resolves nothing inside."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    frame_id: str = Field(min_length=1, description="C08 frame id, opaque to routing.")
    kind: str = Field(default="", description="Investigation kind token; empty unknown.")
    references: tuple[RoutingReference, ...] = Field(
        default=(), description="Frame references as plain data."
    )
    query: str = Field(default="", description="Turn focus text for name overlap.")


class RoutingResult(BaseModel):
    """One routing answer with an explicit terminal outcome."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    hints: tuple[RepoHint, ...] = Field(default=(), description="Ranked, may be empty.")
    strategy: RoutingStrategy = Field(
        default="deterministic", description="Which engine produced the hints."
    )
    model: str = Field(default="", description="Model id that answered; empty for deterministic.")
    inventory_digest: str = Field(default="", description="Snapshot hash behind this answer.")
    route_map_digest: str = Field(
        default="",
        max_length=64,
        description=(
            "Digest of the route map validated and offered for this answer; "
            "empty when no route map was available or none passed validation."
        ),
    )
    outcome: RoutingOutcome = Field(default="no_match", description="Terminal routing outcome.")


class RoutingDecision(BaseModel):
    """One persisted routing answer. Natural key adds strategy: a turn holds
    one row per engine, so agentic and deterministic hints sit side by side.

    Deliberate gap, recorded rather than silently worked around: this model
    (and its backing ``RoutingDecisionRow``) has no ``route_map_digest`` or
    ``source_revisions`` field. Route-map provenance validated for a turn
    (see ``routing.context_version``) survives into the transient
    ``RoutingResult`` and the routing trace log, but not into this
    persisted row — reconstructing which route map backed a historical
    decision needs the log, not this table. Adding that column would need
    a schema migration; none is made here.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    turn_index: int = Field(ge=0, description="Turn number in the run.")
    frame_id: str = Field(min_length=1, description="C08 frame id, opaque to routing.")
    strategy: RoutingStrategy = Field(description="Which engine produced the hints.")
    model: str = Field(default="", description="Logical model; empty for deterministic.")
    inventory_digest: str = Field(
        default="", description="Snapshot hash; equal digests prove paired rows."
    )
    hints: tuple[RepoHint, ...] = Field(default=(), description="Ranked, may be empty.")
    outcome: RoutingOutcome = Field(default="no_match", description="Terminal routing outcome.")


@runtime_checkable
class RepoGuidingAgentPort(Protocol):
    """Rank starting repos. Deterministic: same frame plus inventory, same ranking."""

    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Return ranked repos with reasons and a closed terminal outcome."""
        ...

    async def resolve_scope(
        self,
        tenant_id: str,
        hints: tuple[RepoHint, ...],
        signals: Mapping[str, DatasourceRouteSignals] | None = None,
    ) -> tuple[ScopeHint, ...]:
        """Resolve repo hints to gateway datasource hints, in repo rank order.

        Live signals reorder consult priority without narrowing: verified
        first, hot breaks ties. Reasons carry the firing signals.
        """
        ...


@runtime_checkable
class DatasourceSignalsPort(Protocol):
    """Live liveness per datasource. Advisory ordering input, never admission.

    The agent calls this port; the implementation reads runtime-owned data
    (signals rows plus snapshot windows) and never touches operator services
    or the metadata chain. Absent rows read as default signals: unverified
    and cold, never an error.
    """

    async def signals_for_tenant(self, tenant_id: str) -> Mapping[str, DatasourceRouteSignals]:
        """Every known signal keyed by datasource_id. Empty when none stamped."""
        ...


class RepoInventoryError(ValueError):
    """Inventory store failure. Unknown roots and unreadable stores fail here."""


@runtime_checkable
class RepoInventoryPort(Protocol):
    """Serve the repo inventory. Reads power routing; writes power onboarding.

    Every method carries the tenant: no ambient scope, no bound tenant, no
    cross-tenant reads or writes through any implementation.
    """

    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in stored order. Empty store routes blind."""
        ...

    async def add_or_update(self, tenant_id: str, entry: RepoEntry) -> None:
        """Upsert one entry keyed by (tenant_id, repo_root). Onboarding writes through here."""
        ...

    async def remove(self, tenant_id: str, repo_root: str) -> None:
        """Delete one entry by (tenant_id, repo_root). Unknown rows raise RepoInventoryError."""
        ...


__all__ = [
    "DatasourceRouteSignals",
    "LiveDataRead",
    "LiveDataStatus",
    "DatasourceSignalsPort",
    "RepoEntry",
    "RepoGuidingAgentPort",
    "RepoHint",
    "RepoInventoryError",
    "RepoInventoryPort",
    "RoutingDecision",
    "RoutingReference",
    "RoutingRequest",
    "RoutingOutcome",
    "RoutingResult",
    "RoutingStrategy",
    "LiveDataStatus",
    "ScopeHint",
]
