"""C12 operator routes: shared datasource definitions and verification contracts over fakes."""

from __future__ import annotations

import dataclasses

from operator_harness import (
    FakeClone,
    FakeDbProbe,
    FakeGitHub,
    _bound_client,
    _catalog_client,
    _cloned,
    _credentialed,
    _githubed,
    _mkuser,
    _seeded,
    _tenant_client,
)

from tests.doubles.routing_ports import ScriptedDatasourceSignals


def test_datasource_propose_approve_verify_round_trip() -> None:
    """Propose lists live tables; approve records scope; verify flips the flag."""
    client, _ = _bound_client()
    proposed = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/propose",
        json={"datasource_id": "billing-db", "dialect": "postgresql", "credential": "billing-ro"},
    )
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["tables"] == ["order_item", "orders"]
    approved = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/approve",
        json={
            "datasource_id": "billing-db",
            "dialect": "postgresql",
            "credential": "billing-ro",
            "schemas": ["billing"],
            "tables": ["orders", "order_item"],
        },
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["verified"] is False
    verified = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/verify",
        json={"datasource_id": "billing-db"},
    )
    assert verified.status_code == 200, verified.text
    body = verified.json()
    assert body["verified"] is True
    assert body["credential"] == "billing-ro"


def test_tenant_datasource_crud_round_trip() -> None:
    """Shared datasources define once; members read, admins manage."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(
        base,
        json={
            "datasource_id": "billing-db",
            "dialect": "postgresql",
            "credential": "billing-ro",
            "schemas": ["billing"],
            "tables": ["orders"],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["verified"] is False
    listed = client.get(base)
    assert listed.status_code == 200, listed.text
    assert [row["datasource_id"] for row in listed.json()] == ["billing-db"]
    fetched = client.get(f"{base}/billing-db")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["schemas"] == ["billing"]
    patched = client.patch(f"{base}/billing-db", json={"schemas": ["billing", "audit"]})
    assert patched.status_code == 200, patched.text
    assert patched.json()["schemas"] == ["audit", "billing"]
    ghost = client.get(f"{base}/ghost-db")
    assert ghost.status_code == 404
    removed = client.delete(f"{base}/billing-db")
    assert removed.json() == {"deleted": True}
    assert client.delete(f"{base}/billing-db").json() == {"deleted": False}
    assert client.get(base).json() == []


def test_tenant_datasource_rejects_bad_shape_and_outsiders() -> None:
    """Blank ids, unknown dialects/credentials/tenants fail with named errors."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    assert client.post(base, json={"datasource_id": "  "}).status_code == 400
    bad_dialect = client.post(
        base, json={"datasource_id": "db", "dialect": "sqlite", "credential": "billing-ro"}
    )
    assert bad_dialect.status_code == 400
    ghost_cred = client.post(base, json={"datasource_id": "db", "credential": "ghost"})
    assert ghost_cred.status_code == 400
    assert (
        client.post(
            "/v1/operator/op-1/tenants/Apple-ghost/datasources", json={"datasource_id": "db"}
        ).status_code
        == 404
    )
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    assert member.get(base).status_code == 200
    assert member.post(base, json={"datasource_id": "db"}).status_code == 403
    assert member.patch(f"{base}/billing-db", json={}).status_code == 403
    assert member.delete(f"{base}/billing-db").status_code == 403
    assert member.post(f"{base}/verify", json={"datasource_id": "billing-db"}).status_code == 403


def test_tenant_datasource_verify_flips_flag() -> None:
    """A bounded live probe marks the shared definition verified."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(
        base,
        json={
            "datasource_id": "billing-db",
            "credential": "billing-ro",
            "schemas": ["billing"],
        },
    )
    assert created.status_code == 201, created.text
    verified = client.post(f"{base}/verify", json={"datasource_id": "billing-db"})
    assert verified.status_code == 200, verified.text
    assert verified.json()["verified"] is True
    ghost = client.post(f"{base}/verify", json={"datasource_id": "ghost-db"})
    assert ghost.status_code == 404
    nocred = client.post(base, json={"datasource_id": "bare-db", "credential": ""})
    assert nocred.status_code == 201, nocred.text
    refused = client.post(f"{base}/verify", json={"datasource_id": "bare-db"})
    assert refused.status_code == 400


def test_tenant_datasource_verify_stamps_signals() -> None:
    """A passing probe flips the flag and stamps the signals row for the loop."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    publisher = ScriptedDatasourceSignals()
    services = client.app.state.services
    client.app.state.services = dataclasses.replace(services, signals=publisher)
    created = client.post(
        base,
        json={
            "datasource_id": "billing-db",
            "credential": "billing-ro",
            "schemas": ["billing"],
        },
    )
    assert created.status_code == 201, created.text
    verified = client.post(f"{base}/verify", json={"datasource_id": "billing-db"})
    assert verified.status_code == 200, verified.text
    assert verified.json()["verified"] is True
    assert publisher.marks == [("Apple-billing", "billing-db", True)]


def test_tenant_datasource_delete_cascades_runtime_rows() -> None:
    """Definition delete erases snapshot plus signals plus samples via the erasure seam."""

    class _ScriptedErasure:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        async def aerase(self, tenant_id: str, datasource_id: str) -> dict[str, int]:
            self.calls.append((tenant_id, datasource_id))
            return {"snapshot": 1, "signals": 1, "samples": 2}

    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    eraser = _ScriptedErasure()
    services = client.app.state.services
    client.app.state.services = dataclasses.replace(services, erasure=eraser)
    created = client.post(
        base,
        json={
            "datasource_id": "billing-db",
            "credential": "billing-ro",
            "schemas": ["billing"],
        },
    )
    assert created.status_code == 201, created.text
    removed = client.delete(f"{base}/billing-db")
    assert removed.json() == {"deleted": True}
    assert eraser.calls == [("Apple-billing", "billing-db")]
    again = client.delete(f"{base}/billing-db")
    assert again.json() == {"deleted": False}
    assert eraser.calls == [("Apple-billing", "billing-db")]


def test_tenant_datasource_verify_maps_probe_failures() -> None:
    """A test connection never touches pooled snapshots; failures keep verified False."""
    import asyncio

    client, operator = _bound_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    asyncio.run(
        operator.credentials.put(
            "Apple-billing",
            "ora-ro",
            "db",
            b"oracle+oracledb://ora_ro:s3cret@db.internal:1575/svc?protocol=tcps",
            (),
        )
    )
    created = client.post(
        base,
        json={
            "datasource_id": "ora-db",
            "dialect": "oracle",
            "credential": "ora-ro",
            "schemas": ["epc"],
        },
    )
    assert created.status_code == 201, created.text
    for reason, status in (("refused", 400), ("timeout", 504), ("unavailable", 502)):
        probe = FakeDbProbe(reason=reason)
        client.app.state.db_probe = probe
        response = client.post(f"{base}/verify", json={"datasource_id": "ora-db"})
        assert response.status_code == status, (reason, response.text)
        assert probe.attempts == [
            ("oracle+oracledb://ora_ro:s3cret@db.internal:1575/svc?protocol=tcps", "oracle")
        ]
    fetched = client.get(f"{base}/ora-db")
    assert fetched.json()["verified"] is False


def test_validate_prefers_catalog_over_profile_bindings() -> None:
    """Catalog definitions resolve repo claims without profile bindings."""
    client = _cloned(_githubed(_seeded(), FakeGitHub()), FakeClone())
    _credentialed(client)
    created = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/datasources",
        json={"datasource_id": "billing", "credential": "github", "schemas": ["public"]},
    )
    assert created.status_code == 201, created.text
    apped = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications",
        json={"name": "shop", "repos": ["acme/shop"], "services": ["api"]},
    )
    assert apped.status_code == 201, apped.text
    captured = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/repos/capture",
        json={
            "remote": "https://github.com/acme/shop",
            "services": ["api"],
            "datasources": ["billing"],
        },
    )
    assert captured.status_code == 201, captured.text
    patched = client.patch(
        "/v1/operator/op-1/tenants/Apple-billing/repos/acme/shop",
        json={"datasource_schemas": {"billing": ["public"]}},
    )
    assert patched.status_code == 200, patched.text
    checked = client.post("/v1/operator/op-1/tenants/Apple-billing/applications/shop/validate")
    assert checked.status_code == 200, checked.text
    assert "unbound-datasource" not in [finding["code"] for finding in checked.json()]


def test_datasource_routes_refuse_off_shape() -> None:
    """Unknown dialects, credentials, and datasources fail with named errors."""
    client, _ = _bound_client()
    bad_dialect = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/propose",
        json={"datasource_id": "billing-db", "dialect": "sqlite", "credential": "billing-ro"},
    )
    assert bad_dialect.status_code == 400
    ghost_credential = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/propose",
        json={"datasource_id": "billing-db", "dialect": "postgresql", "credential": "ghost"},
    )
    assert ghost_credential.status_code == 404
    ghost_verify = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/verify",
        json={"datasource_id": "ghost-db"},
    )
    assert ghost_verify.status_code == 404


def test_datasource_connection_returns_non_secret_metadata() -> None:
    """The Edit form reads host/port/service; userinfo never leaves the store."""
    import asyncio

    client, operator = _bound_client()
    asyncio.run(
        operator.credentials.put(
            "Apple-billing",
            "ora-ro",
            "db",
            b"oracle+oracledb://ora_ro:s3cret@db.internal:1575/svc?protocol=tcps",
            (),
        )
    )
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(
        base,
        json={"datasource_id": "ora-db", "dialect": "oracle", "credential": "ora-ro"},
    )
    assert created.status_code == 201, created.text
    seen = client.get(f"{base}/ora-db/connection")
    assert seen.status_code == 200, seen.text
    assert seen.json() == {
        "host": "db.internal",
        "port": "1575",
        "database": "svc",
        "tcps": True,
    }
    assert "s3cret" not in seen.text
    assert "ora_ro" not in seen.text


def test_datasource_connection_refuses_missing_pieces() -> None:
    """Unknown rows, revoked credentials, and unreadable DSNs fail named."""
    import asyncio

    client, operator = _bound_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    assert client.get(f"{base}/ghost-db/connection").status_code == 404
    bare = client.post(base, json={"datasource_id": "bare-db", "credential": ""})
    assert bare.status_code == 201, bare.text
    assert client.get(f"{base}/bare-db/connection").status_code == 400
    asyncio.run(operator.credentials.put("Apple-billing", "junk-ro", "db", b"not a dsn", ()))
    junk = client.post(base, json={"datasource_id": "junk-db", "credential": "junk-ro"})
    assert junk.status_code == 201, junk.text
    assert client.get(f"{base}/junk-db/connection").status_code == 422
    created = client.post(base, json={"datasource_id": "billing-db", "credential": "billing-ro"})
    assert created.status_code == 201, created.text
    revoked = client.delete("/v1/operator/op-1/tenants/Apple-billing/credentials/billing-ro")
    assert revoked.json() == {"revoked": True}
    assert client.get(f"{base}/billing-db/connection").status_code == 404


def test_tenant_datasource_stats_polling_opt_out_round_trip() -> None:
    """The poller flag defaults off, patches on, and survives unrelated edits."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(
        base,
        json={
            "datasource_id": "billing-db",
            "credential": "billing-ro",
            "schemas": ["billing"],
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["stats_polling_disabled"] is False
    opted_out = client.patch(f"{base}/billing-db", json={"stats_polling_disabled": True})
    assert opted_out.status_code == 200, opted_out.text
    assert opted_out.json()["stats_polling_disabled"] is True
    rescoped = client.patch(f"{base}/billing-db", json={"schemas": ["billing", "audit"]})
    assert rescoped.status_code == 200, rescoped.text
    assert rescoped.json()["stats_polling_disabled"] is True
    assert rescoped.json()["schemas"] == ["audit", "billing"]


def test_propose_lists_qualified_tables() -> None:
    """Proposal display carries owner-qualified names, sorted."""
    from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
    from inquest.edge.deps import EdgeServices
    from tests.doubles import ScriptedCatalog

    client, _ = _bound_client()

    def table(schema: str, name: str) -> TableSchema:
        return TableSchema(
            table_ref=TableRef(datasource_id="billing-db", schema_name=schema, table_name=name),
            columns=(ColumnSchema(name="id", data_type="INTEGER", nullable=False),),
            primary_key=("id",),
            foreign_keys=(),
        )

    services = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=ScriptedCatalog(
            table("billing", "orders"),
            table("audit", "orders"),
            tenant_id="Apple-billing",
            datasource_id="billing-db",
        ),
        evidence=services.evidence,
        checkout_root=services.checkout_root,
    )
    proposed = client.post(
        "/v1/operator/op-1/tenants/Apple-billing/applications/shop/datasources/propose",
        json={"datasource_id": "billing-db", "dialect": "postgresql", "credential": "billing-ro"},
    )
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["tables"] == ["audit.orders", "billing.orders"]
