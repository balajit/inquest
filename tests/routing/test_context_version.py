"""CXT-04 regression: route-map provenance is validated against the live context."""

from __future__ import annotations

from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing.context_version import build_context_version, validate_route_map


def _details(
    registry_digest: str = "reg-1", revision: str = "sha-1"
) -> tuple[RepositoryDetails, ...]:
    return (
        RepositoryDetails(
            tenant_id="t",
            repo_root="shop/checkout",
            name="checkout",
            registry_digest=registry_digest,
            source_revision=revision,
        ),
    )


def _route_map(
    tenant_id: str = "t", registry_digest: str = "", corpus_digest: str = ""
) -> RouteMap:
    return RouteMap(
        tenant_id=tenant_id,
        registry_digest=registry_digest,
        corpus_digest=corpus_digest,
        digest="map-1",
    )


def test_matching_revisions_are_accepted() -> None:
    """CXT-04 #1: matching inventory/registry revisions are accepted."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    route_map = _route_map(registry_digest=context.registry_digest)
    accepted, read = validate_route_map(context, route_map)
    assert accepted is route_map
    assert read.status == "available_with_data"


def test_registry_digest_mismatch_is_rejected_as_stale() -> None:
    """CXT-04 #2: a different registry digest is rejected, never silently used."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    route_map = _route_map(registry_digest="some-other-registry-digest")
    accepted, read = validate_route_map(context, route_map)
    assert accepted is None
    assert read.status == "stale_revision"
    assert "registry_digest" in read.detail


def test_corpus_digest_mismatch_is_rejected_as_stale_when_known() -> None:
    """CXT-04 #3: a different corpus digest is rejected when an expected value is known."""
    details = _details()
    context = build_context_version("t", "inv-1", details, corpus_digest="corpus-current")
    route_map = _route_map(registry_digest=context.registry_digest, corpus_digest="corpus-stale")
    accepted, read = validate_route_map(context, route_map)
    assert accepted is None
    assert read.status == "stale_revision"
    assert "corpus_digest" in read.detail


def test_tenant_mismatch_is_rejected_before_use() -> None:
    """CXT-04 #4: a tenant mismatch is rejected before any graph tool can read the map."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    route_map = _route_map(tenant_id="other-tenant", registry_digest=context.registry_digest)
    accepted, read = validate_route_map(context, route_map)
    assert accepted is None
    assert read.status == "unavailable"
    assert "tenant" in read.detail


def test_cache_absence_is_typed_unavailable_not_empty_graph() -> None:
    """CXT-04 #5: a cache miss stays a typed unavailable condition."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    accepted, read = validate_route_map(context, None)
    assert accepted is None
    assert read.status == "unavailable"


def test_inventory_only_fallback_remains_possible_with_explicit_status() -> None:
    """CXT-04 #7: inventory-only routing stays possible; missing topology is explicit."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    accepted, read = validate_route_map(context, None)
    assert accepted is None
    assert read.status in ("unavailable", "not_configured", "stale_revision")
    assert read.provenance == "route_map"


def test_context_version_carries_bounded_source_revisions_never_raw_content() -> None:
    """CXT-04 #8: the context version records bounded digests/revisions only."""
    details = _details(revision="deadbeef1234")
    context = build_context_version("t", "inv-1", details)
    assert context.source_revisions == {"shop/checkout": "deadbeef1234"}
    assert context.tenant_id == "t"
    assert context.inventory_digest == "inv-1"


def test_populated_map_with_empty_registry_digest_is_rejected_not_verified() -> None:
    """P1-04 #1: an empty registry_digest on the candidate map is missing
    provenance, never a pass-by-omission. This is the exact bug: the prior
    comparison only ran when both sides were non-empty, so an empty
    route_map.registry_digest silently skipped validation and returned
    available_with_data."""
    details = _details(registry_digest="reg-current")
    context = build_context_version("t", "inv-1", details)
    assert context.registry_digest  # the expected value is genuinely known
    route_map = _route_map(registry_digest="")
    accepted, read = validate_route_map(context, route_map)
    assert accepted is None
    assert read.status == "unavailable"
    assert "registry_digest" in read.detail


def test_missing_required_provenance_never_reports_verified() -> None:
    """P1-04 #2: missing required provenance is unavailable, never available_with_data."""
    details = _details(registry_digest="reg-current")
    context = build_context_version("t", "inv-1", details)
    route_map = _route_map(registry_digest="")
    _, read = validate_route_map(context, route_map)
    assert read.status != "available_with_data"


def test_source_revisions_are_propagated_not_independently_validated() -> None:
    """P1-04 #4 (scope honesty): RouteMap carries no per-repo source revision
    or inventory digest to compare against, so a differing source_revisions
    map between two context versions built from different registry details
    has no bearing on validate_route_map's verdict — this is an explicit
    scope boundary, not a silently-skipped check pretending to validate
    something it cannot. The context version still carries and exposes the
    pinned revisions for the caller (propagation), proven separately below.
    """
    old_details = _details(registry_digest="reg-1", revision="sha-old")
    new_details = _details(registry_digest="reg-1", revision="sha-new")
    old_context = build_context_version("t", "inv-1", old_details)
    new_context = build_context_version("t", "inv-2", new_details)
    assert old_context.source_revisions != new_context.source_revisions
    assert old_context.registry_digest == new_context.registry_digest
    route_map = _route_map(registry_digest=old_context.registry_digest)
    # Same registry_digest in both contexts: both accept the same map,
    # because registry_digest is the only field this function validates.
    accepted_old, read_old = validate_route_map(old_context, route_map)
    accepted_new, read_new = validate_route_map(new_context, route_map)
    assert accepted_old is route_map
    assert accepted_new is route_map
    assert read_old.status == read_new.status == "available_with_data"


def test_no_independent_digest_source_is_fabricated() -> None:
    """Do not invent an independent corpus-digest source: when the context
    has no corpus_digest, the detail explicitly says so rather than
    claiming full verification, and the route map's own corpus_digest is
    never used as proof of its own freshness."""
    details = _details()
    context = build_context_version("t", "inv-1", details)
    assert context.corpus_digest == ""
    route_map = _route_map(registry_digest=context.registry_digest, corpus_digest="self-reported")
    accepted, read = validate_route_map(context, route_map)
    assert accepted is route_map
    assert "corpus_digest not independently verified" in read.detail
