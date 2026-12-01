"""Repository context version. Ties tenant, source, and derived-artifact digests.

Cached topology (RouteMap) and the live inventory/registry can drift apart:
a tenant-keyed cache hit is not proof that its registry/corpus capture
matches the registry rows the router holds right now. This module pins one
immutable version and validates a candidate route map against it before the
map is exposed to the model. A mismatch never silently "wins" by being used
anyway; it is reported as an explicit stale/unavailable status.

Corpus-digest cross-validation is intentionally partial: there is no
independent "current corpus digest for this tenant" source at the routing
layer today (only the route map's own self-reported corpus_digest). See the
docstring on ``validate_route_map`` for the exact scope of what is checked.

Scope of what this module actually validates, stated precisely so the
implementation never claims more than it proves: tenant identity and
registry_digest compatibility between the candidate ``RouteMap`` and the
registry rows the router currently holds. ``inventory_digest`` and
``source_revisions`` on ``RepositoryContextVersion`` are provenance that is
pinned and (via ``RoutingResult.route_map_digest``) propagated to the
result boundary — they are not independently validated here because
``RouteMap`` has no corresponding fields to compare them against.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field

from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing.model import LiveDataRead


class RepositoryContextVersion(BaseModel):
    """One immutable pin: tenant, source revisions, and the digests in play.

    Built once per routing ask from the inventory and registry details the
    router already holds; never mutated afterward. ``corpus_digest`` is left
    empty when no independent current-corpus source is available — a known
    limitation, not a silent pass. ``route_map_digest`` is filled in once a
    candidate map is validated, so it can be recorded in the routing trace
    and later handed to source retrieval unmodified.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    inventory_digest: str = Field(default="", description="Router-facing snapshot hash.")
    registry_digest: str = Field(
        default="", description="Aggregate digest over the registry rows the router holds."
    )
    corpus_digest: str = Field(
        default="",
        description="Independently-known current corpus digest; empty when unavailable.",
    )
    route_map_digest: str = Field(
        default="", description="Digest of the route map validated against this version."
    )
    source_revisions: dict[str, str] = Field(
        default_factory=dict, description="repo_root to pinned source_revision, bounded."
    )


def registry_digest_for(details: tuple[RepositoryDetails, ...]) -> str:
    """Aggregate digest over ordered per-repo registry digests.

    Mirrors ``inquest.registry.services.registry_digest`` without importing
    it: that module already imports from ``inquest.routing.services``, so
    importing it back here would close a cycle. Same algorithm, same result.
    """
    ordered = sorted(details, key=lambda item: item.repo_root)
    canonical = json.dumps(
        [
            {"repo_root": item.repo_root, "registry_digest": item.registry_digest}
            for item in ordered
        ],
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_context_version(
    tenant_id: str,
    inventory_digest: str,
    details: tuple[RepositoryDetails, ...],
    *,
    corpus_digest: str = "",
) -> RepositoryContextVersion:
    """Pin one context version from the inventory digest and registry rows held now."""
    return RepositoryContextVersion(
        tenant_id=tenant_id,
        inventory_digest=inventory_digest,
        registry_digest=registry_digest_for(details),
        corpus_digest=corpus_digest,
        source_revisions={
            item.repo_root: item.source_revision for item in details if item.source_revision
        },
    )


def validate_route_map(
    context: RepositoryContextVersion, route_map: RouteMap | None
) -> tuple[RouteMap | None, LiveDataRead]:
    """Accept or reject a candidate route map against the pinned context version.

    Checks, in order:

    1. Presence: ``None`` stays ``None`` with ``unavailable``/caller-supplied
       status (callers pass that distinction in before calling this).
    2. Tenant: a mismatch is rejected outright as ``unavailable`` — a
       cross-tenant map must never reach a graph tool.
    3. Registry digest: compared against the registry rows the router holds
       right now (``context.registry_digest``). When that expected value is
       known (non-empty) but the candidate map has no registry_digest at
       all, that is missing required provenance — rejected as
       ``unavailable``, never treated as a pass because the comparison
       could not run. A known mismatch is ``stale_revision``.
    4. Corpus digest: compared only when ``context.corpus_digest`` is
       non-empty. When it is empty (no independent current-corpus source
       wired yet), this check is skipped and the gap is carried in
       ``detail``, never silently treated as a pass.

    Scope note: this function validates tenant identity and registry_digest
    compatibility only. ``context.inventory_digest`` and
    ``context.source_revisions`` are carried on the context version for
    propagation to the caller (see ``build_context_version`` and the
    ``route_map_digest``/context-version fields on ``RoutingResult``) but
    have no independent counterpart on ``RouteMap`` to compare against
    today, so they are not — and must not be claimed to be — validated
    here. A ``RouteMap`` carries no inventory digest or per-repo source
    revision of its own; there is nothing on this object to check them
    against.

    A rejected map is never returned; the caller falls back to
    inventory-only routing and the model is told topology is unavailable.
    """
    if route_map is None:
        return None, LiveDataRead(status="unavailable", provenance="route_map")
    if route_map.tenant_id != context.tenant_id:
        return None, LiveDataRead(
            status="unavailable",
            provenance="route_map",
            detail="tenant mismatch",
        )
    if context.registry_digest:
        if not route_map.registry_digest:
            return None, LiveDataRead(
                status="unavailable",
                provenance="route_map",
                detail="route map missing registry_digest",
            )
        if route_map.registry_digest != context.registry_digest:
            return None, LiveDataRead(
                status="stale_revision",
                provenance="route_map",
                detail="registry_digest mismatch",
            )
    if context.corpus_digest and route_map.corpus_digest:
        if route_map.corpus_digest != context.corpus_digest:
            return None, LiveDataRead(
                status="stale_revision",
                provenance="route_map",
                detail="corpus_digest mismatch",
            )
        return route_map, LiveDataRead(status="available_with_data", provenance="route_map")
    detail = "" if context.corpus_digest else "corpus_digest not independently verified"
    return route_map, LiveDataRead(
        status="available_with_data",
        provenance="route_map",
        detail=detail,
    )


__all__ = [
    "RepositoryContextVersion",
    "build_context_version",
    "registry_digest_for",
    "validate_route_map",
]
