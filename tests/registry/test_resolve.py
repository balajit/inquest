"""Registry resolution: index targets, recompute flips, self never resolves."""

from __future__ import annotations

from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.resolve import (
    adoption_eligible,
    build_target_index,
    refresh_kind,
    refresh_provisional_row,
    resolve_registry,
)
from inquest.registry.services import stamp_details


def _details(root: str, **overrides: object) -> RepositoryDetails:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "repo_root": root,
        "name": root.rsplit("/", 1)[-1],
        "services": (),
        "datasources": (),
    }
    fields.update(overrides)
    return RepositoryDetails(**fields)  # type: ignore[arg-type]


def _edge(from_root: str, logical: str) -> ServiceConnection:
    return ServiceConnection(
        from_repo_root=from_root,
        to_qualified=None,
        to_logical=logical,
        via="rest-client:OrderClient",
        status="UNRESOLVED",
        reason="logical-only",
    )


def test_index_covers_services_provides_aliases() -> None:
    """Every known name maps to its repo root, case-insensitively."""
    rows = (
        _details("acme/shop", services=("shop",), aliases=("ShopAlias",)),
        _details("acme/lib", provides=("com.acme:ledger",)),
    )
    index = build_target_index(rows)
    assert index["shop"] == "acme/shop"
    assert index["shopalias"] == "acme/shop"
    assert index["com.acme:ledger"] == "acme/lib"


def test_recompute_flips_arriving_targets() -> None:
    """An UNRESOLVED edge flips RESOLVED when its target is captured."""
    calling = stamp_details(_details("acme/app", external_services=(_edge("acme/app", "shop"),)))
    target = stamp_details(_details("acme/shop", services=("shop",)))
    (flipped, untouched) = resolve_registry((calling, target))
    assert flipped.external_services[0].status == "RESOLVED"
    assert flipped.external_services[0].reason == "target:acme/shop"
    assert flipped.registry_digest != calling.registry_digest
    assert untouched.registry_digest == target.registry_digest


def test_recompute_never_resolves_self() -> None:
    """A repo does not depend on itself, even on exact name match."""
    row = stamp_details(
        _details("acme/shop", services=("shop",), external_services=(_edge("acme/shop", "shop"),))
    )
    (same,) = resolve_registry((row,))
    assert same.external_services[0].status == "UNRESOLVED"
    assert same.registry_digest == row.registry_digest


def test_recompute_preserves_unknown_targets() -> None:
    """Edges without a target keep their status, reason, and digest."""
    row = stamp_details(_details("acme/app", external_services=(_edge("acme/app", "ghost"),)))
    (same,) = resolve_registry((row,))
    assert same.external_services[0].status == "UNRESOLVED"
    assert same.external_services[0].reason == "logical-only"
    assert same is row


def test_edgeless_rows_pass_through_identity() -> None:
    """Rows without edges skip stamping entirely."""
    row = stamp_details(_details("acme/lib", provides=("com.acme:ledger",)))
    (same,) = resolve_registry((row,))
    assert same is row


def _provisional(root: str, **overrides: object) -> RepositoryDetails:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "repo_root": root,
        "name": root.rsplit("/", 1)[-1],
        "services": (),
        "datasources": (),
        "evidence": {"provisional": True},
    }
    fields.update(overrides)
    return RepositoryDetails(**fields)  # type: ignore[arg-type]


def test_refresh_replaces_matching_mined_fields() -> None:
    """Stored fallbacks equal to recorded mined values refresh to re-mined."""
    row = _provisional(
        "acme/shop",
        services=("shop-slug",),
        datasources=("acme/shop",),
        evidence={
            "provisional": True,
            "mined_services": ["shop-slug"],
            "mined_datasources": ["acme/shop"],
        },
    )
    refreshed = refresh_provisional_row(row, ("shop",), ("oracle",), ("shop",))
    assert refreshed is not None
    assert refreshed.services == ("shop",)
    assert refreshed.datasources == ("oracle",)
    assert refreshed.provides == ("shop",)
    assert refreshed.kind == "library"
    assert refreshed.evidence["mined_services"] == ["shop"]


def test_refresh_keeps_curator_touched_fields() -> None:
    """Fields diverging from recorded mined values are curator-owned."""
    row = _provisional(
        "acme/shop",
        services=("curated-api",),
        datasources=("oracle",),
        evidence={
            "provisional": True,
            "mined_services": ["shop"],
            "mined_datasources": ["oracle"],
        },
    )
    refreshed = refresh_provisional_row(row, ("shop",), ("oracle",), ("shop",))
    assert refreshed is not None
    assert refreshed.services == ("curated-api",)
    assert refreshed.datasources == ("oracle",)
    assert refreshed.provides == ("shop",)


def test_refresh_kind_promotes_on_routes() -> None:
    """Route evidence promotes to service; absence demotes to library."""
    row = stamp_details(_details("acme/app"))
    promoted = refresh_kind(row, True)
    assert promoted is not None
    assert promoted.kind == "service"
    assert promoted.evidence["kind_source"] == "routes"
    demoted = refresh_kind(promoted, False)
    assert demoted is not None
    assert demoted.kind == "library"
    assert demoted.evidence["kind_source"] == "default"
    assert refresh_kind(demoted, False) is None


def test_refresh_kind_keeps_asserted() -> None:
    """Curator overrides never move on re-mining."""
    row = stamp_details(
        _details("acme/app", evidence={"kind_source": "asserted", "provisional": True})
    )
    assert refresh_kind(row, True) is None
    assert refresh_kind(row, False) is None


def test_refresh_skips_asserted_and_fresh_rows() -> None:
    """Non-provisional rows and already-fresh rows return None."""
    asserted = _details("acme/shop", services=("api",))
    assert refresh_provisional_row(asserted, ("shop",), (), ()) is None
    fresh = _provisional(
        "acme/shop",
        services=("shop",),
        datasources=("oracle",),
        provides=("shop",),
        kind="service",
        evidence={
            "provisional": True,
            "mined_services": ["shop"],
            "mined_datasources": ["oracle"],
            "mined_provides": ["shop"],
        },
    )
    assert refresh_provisional_row(fresh, ("shop",), ("oracle",), ("shop",)) is None


def test_refresh_strips_self_root_scopes() -> None:
    """Canonical-root datasources refresh even when mined records diverge."""
    row = _provisional(
        "acme/shop",
        services=("shop",),
        datasources=("acme/shop",),
        evidence={
            "provisional": True,
            "mined_services": ["shop"],
            "mined_datasources": [],
        },
    )
    refreshed = refresh_provisional_row(row, ("shop",), ("oracle",), ("shop",))
    assert refreshed is not None
    assert refreshed.datasources == ("oracle",)


def test_adoption_eligibility_rules() -> None:
    """Eligible means provisional, served, resolved, and bound."""
    row = _provisional(
        "acme/shop",
        services=("shop",),
        datasources=("billing",),
        external_services=(_edge("acme/shop", "ghost"),),
    )
    ok, reasons = adoption_eligible(row, {"billing"})
    assert not ok and reasons == ["unresolved-edges:1"]
    bound = row.model_copy(
        update={
            "external_services": (),
            "datasource_schemas": {"billing": ["public"]},
        }
    )
    ok, reasons = adoption_eligible(bound, {"billing"})
    assert ok and reasons == []
    assert adoption_eligible(_details("acme/shop", services=("api",)), {"db"}) == (
        False,
        ["already-adopted"],
    )
    assert adoption_eligible(_provisional("acme/lib", datasources=("billing",)), {"billing"}) == (
        False,
        ["no-services"],
    )
