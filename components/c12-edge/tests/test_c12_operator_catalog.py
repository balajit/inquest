"""C12 operator routes: catalog scope enforcement and key-table ranking contracts over fakes."""

from __future__ import annotations

from pathlib import Path

import pytest
from operator_harness import (
    _SHOP,
    FakeClone,
    FakeGitHub,
    _bound_client,
    _cloned,
    _githubed,
    _mkuser,
    _real_checkout,
    _seeded,
    _tenant_client,
)


def test_catalog_capture_enforces_binding_scope() -> None:
    """Verified bindings narrow pulls; unverified or wide pulls refuse closed."""
    client, _ = _bound_client()
    body = {
        "tenant_id": "Apple-billing",
        "source": {
            "datasource_id": "billing-db",
            "dialect": "postgresql",
            "dsn": "postgresql://db:5432/orders",
        },
    }
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/approve",
        json={
            "datasource_id": "billing-db",
            "dialect": "postgresql",
            "credential": "billing-ro",
            "schemas": ["billing"],
            "tables": ["orders", "order_item"],
        },
    )
    unverified = client.post("/v1/catalog/capture", json=body)
    assert unverified.status_code == 400
    assert "not verified" in unverified.json()["error"]
    client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/verify",
        json={"datasource_id": "billing-db"},
    )
    scoped = client.post("/v1/catalog/capture", json=body)
    assert scoped.status_code == 200, scoped.text
    wide = client.post("/v1/catalog/capture", json={**body, "table_allowlist": ["orders", "ghost"]})
    assert wide.status_code == 400
    assert "ghost" in wide.json()["error"]
    narrow = client.post("/v1/catalog/capture", json={**body, "table_allowlist": ["orders"]})
    assert narrow.status_code == 200, narrow.text
    rescope = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/approve",
        json={
            "datasource_id": "billing-db",
            "dialect": "postgresql",
            "credential": "billing-ro",
            "schemas": ["billing"],
            "tables": ["orders"],
        },
    )
    assert rescope.json()["verified"] is False
    assert client.post("/v1/catalog/capture", json=body).status_code == 400


def test_key_tables_ranks_over_a_real_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Static DDL plus mined calls plus recorded owns rank with reasons."""
    import asyncio

    _real_checkout(tmp_path, monkeypatch, _SHOP.parent / "sample-java-db")
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    from inquest.registry.assembly import onboard_repository

    stored = onboard_repository(
        "Apple-billing",
        "acme/shop",
        "shop",
        ("shop-service",),
        ("postgresql",),
        "Shop monolith.",
        owns=("audit_log",),
    )
    services = client.app.state.operator_services
    asyncio.run(services.registry.record(stored))
    member = _tenant_client(client, "u-9")
    # NOTE: u-9 is unknown here; members read only with a live grant.
    assert (
        member.post(
            "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop/key-tables", json={}
        ).status_code
        == 403
    )
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop/key-tables",
        json={"datasource_id": "default", "limit": 20},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repo_root"] == "acme/shop"
    assert body["datasource_id"] == "default"
    assert body["tables"], "expected ranked tables over the fixture checkout"
    names = [row["table_name"] for row in body["tables"]]
    assert "audit_log" in names
    by_name = {row["table_name"]: row for row in body["tables"]}
    assert "owns" in by_name["audit_log"]["reasons"]


def test_key_tables_snapshot_branch_adds_velocity_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored snapshot promotes hot tables with write/freshness/trend reasons."""
    import asyncio
    from datetime import UTC, datetime

    from inquest.edge.deps import EdgeServices
    from inquest.runtime.db import (
        DatabaseCatalogService,
        DatabaseDialect,
        InMemoryCatalogStore,
        ReflectedTable,
        StoredCatalog,
        TableOutcome,
        TableWindowFold,
        fingerprint_tables,
        reflect_to_tables,
    )
    from tests.doubles import AllowAllGrants

    _real_checkout(tmp_path, monkeypatch, _SHOP.parent / "sample-java-db")
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    from inquest.registry.assembly import onboard_repository

    stored = onboard_repository(
        "Apple-billing",
        "acme/shop",
        "shop",
        ("shop-service",),
        ("postgresql",),
        "Shop monolith.",
        owns=("audit_log",),
    )
    services = client.app.state.operator_services
    asyncio.run(services.registry.record(stored))
    now = datetime.now(UTC)
    reflected = [ReflectedTable(name="audit_log", columns=(), primary_key=(), foreign_keys=())]
    snapshot = StoredCatalog(
        tenant_id="Apple-billing",
        datasource_id="default",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint_tables(reflected),
        tables=reflect_to_tables(reflected, "default"),
        counts={"audit_log": 5000},
        counts_at=now,
        outcomes={},
        trend_outcomes={"audit_log": TableOutcome.CHURN},
        windows={"audit_log": TableWindowFold(last_count=5000, last_ts=now, v_24h=500.0)},
        reflected_at=now,
        checked_at=now,
    )
    edge = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=edge.code_search,
        log_search=edge.log_search,
        catalog=DatabaseCatalogService(AllowAllGrants(), InMemoryCatalogStore([snapshot])),
        evidence=edge.evidence,
        checkout_root=edge.checkout_root,
    )
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    response = member.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop/key-tables",
        json={"datasource_id": "default", "limit": 20},
    )
    assert response.status_code == 200, response.text
    by_name = {row["table_name"]: row for row in response.json()["tables"]}
    assert "audit_log" in by_name
    reasons = by_name["audit_log"]["reasons"]
    assert "owns" in reasons
    assert any(reason.startswith("write:+") for reason in reasons)
    assert "churn" in reasons
