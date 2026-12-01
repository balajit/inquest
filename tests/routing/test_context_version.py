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
