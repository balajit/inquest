"""Registry domain tests: digests, projection, ordering. Synthetic fixtures only."""

from __future__ import annotations

import pytest

from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.services import (
    assemble_registry,
    registry_content_digest,
    stamp_details,
    to_repo_entry,
)


def _details(**overrides: object) -> RepositoryDetails:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "repo_root": "shop/checkout",
        "name": "checkout",
        "services": ("checkout-handler",),
        "datasources": ("checkout",),
        "owns": ("orders",),
        "aliases": ("checkout",),
        "summary": "Takes payment for orders.",
    }
    fields.update(overrides)
    return RepositoryDetails(**fields)  # type: ignore[arg-type]


def test_projection_carries_router_fields() -> None:
    """Registry details project to the exact router inventory row."""
    entry = to_repo_entry(_details())
    assert entry.repo_root == "shop/checkout"
    assert entry.kind == "library"
    assert entry.service_names == ("checkout-handler",)
    assert entry.provides == ()
    assert entry.datasource_ids == ("checkout",)
    assert entry.owns == ("orders",)
    assert entry.exposed_paths == ()
    assert entry.summary == "Takes payment for orders."


def test_projection_carries_kind_and_provides() -> None:
    """Library rows project their kind and coordinates to the router row."""
    entry = to_repo_entry(_details(kind="library", services=(), provides=("com.acme:ledger",)))
    assert entry.kind == "library"
    assert entry.service_names == ()
    assert entry.provides == ("com.acme:ledger",)


def test_kind_change_moves_both_digests() -> None:
    """Kind flips move the router digest and the registry digest."""
    before = stamp_details(_details())
    after = stamp_details(_details(kind="service"))
    assert before.inventory_digest != after.inventory_digest
    assert before.registry_digest != after.registry_digest


def test_projection_carries_exposed_paths() -> None:
    """Served routes project to the router row; aliases stay readable."""
    entry = to_repo_entry(_details(exposed_paths=("/v1/orders", "/v1/orders/{id}")))
    assert entry.exposed_paths == ("/v1/orders", "/v1/orders/{id}")


def test_stamp_pins_both_digests() -> None:
    """Stamping records the router digest plus the full registry digest."""
    stamped = stamp_details(_details())
    assert len(stamped.inventory_digest) == 16
    assert len(stamped.registry_digest) == 16
    assert stamped.inventory_digest != stamped.registry_digest


def test_summary_change_moves_both_digests() -> None:
    """Curated summary edits move the router digest and the registry digest."""
    before = stamp_details(_details())
    after = stamp_details(_details(summary="Takes payment for orders fast."))
    assert before.inventory_digest != after.inventory_digest
    assert before.registry_digest != after.registry_digest


def test_connection_change_moves_only_registry_digest() -> None:
    """New edges never perturb routing; they move the registry digest alone."""
    edge = ServiceConnection(
        from_repo_root="shop/checkout",
        to_logical="pricing",
        via="rest-client",
        paths=("/price",),
        status="UNRESOLVED",
        reason="logical only",
    )
    before = stamp_details(_details())
    after = stamp_details(_details(external_services=(edge,)))
    assert before.inventory_digest == after.inventory_digest
    assert before.registry_digest != after.registry_digest
    assert registry_content_digest(after) == after.registry_digest


def test_unresolved_stays_explicit() -> None:
    """Unresolved externals round-trip with status and reason intact."""
    stamped = stamp_details(
        _details(
            external_services=(
                ServiceConnection(
                    from_repo_root="shop/checkout",
                    to_logical="ghost",
                    via="config-key",
                    status="UNRESOLVED",
                    reason="env-only",
                ),
            )
        )
    )
    (edge,) = stamped.external_services
    assert edge.status == "UNRESOLVED"
    assert edge.reason == "env-only"
    assert edge.to_qualified is None


def test_assemble_orders_and_digests() -> None:
    """Registry assembles in repo_root order with a deterministic digest."""
    second = stamp_details(_details(repo_root="shop/pricing", name="pricing"))
    first = stamp_details(_details())
    registry = assemble_registry("t", (second, first))
    assert [item.repo_root for item in registry.repositories] == [
        "shop/checkout",
        "shop/pricing",
    ]
    assert assemble_registry("t", (first, second)) == registry


def test_evidence_only_change_moves_registry_digest() -> None:
    """Provenance edits show up in the registry digest, never in routing."""
    before = stamp_details(_details(evidence={"captured_by": "scan-a"}))
    after = stamp_details(_details(evidence={"captured_by": "scan-b"}))
    assert before.inventory_digest == after.inventory_digest
    assert before.registry_digest != after.registry_digest


def test_repo_root_normalizes_trailing_slash() -> None:
    """Anchors with trailing slashes collapse to one natural key."""
    assert _details(repo_root="shop/checkout/").repo_root == "shop/checkout"


def test_exposed_path_change_moves_both_digests() -> None:
    """Served-route edits move the router digest and the registry digest."""
    before = stamp_details(_details())
    after = stamp_details(_details(exposed_paths=("/v1/orders",)))
    assert before.inventory_digest != after.inventory_digest
    assert before.registry_digest != after.registry_digest


def test_blank_service_entry_refuses() -> None:
    """Whitespace-only services never become inventory rows."""
    with pytest.raises(ValueError, match="blank entry"):
        _details(services=(" ",))
