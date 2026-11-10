"""C12 operator routes: per-datasource signals and on-demand sample-now over fakes."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from operator_harness import _bound_client, _catalog_client, _mkuser, _tenant_client

from inquest.operator.poller import PollerDeps
from inquest.routing.model import DatasourceRouteSignals
from inquest.routing.signals import DbDatasourceSignalsReader
from inquest.runtime.db import (
    DatabaseDialect,
    ReflectedTable,
    StoredCatalog,
    TableSample,
    TableWindowFold,
    reflect_to_tables,
)
from tests.doubles.routing_ports import ScriptedDatasourceSignals


class _Snapshots:
    """Poller snapshot fake: one stored row plus the dual-write audit trail."""

    def __init__(self, rows: list[StoredCatalog] | None = None) -> None:
        self.rows = {(row.tenant_id, row.datasource_id): row for row in (rows or [])}
        self.writes: list[tuple[StoredCatalog, int]] = []

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        return self.rows.get((tenant_id, datasource_id))

    async def aput_with_samples(
        self, snapshot: StoredCatalog, samples: list[TableSample]
    ) -> StoredCatalog:
        self.rows[(snapshot.tenant_id, snapshot.datasource_id)] = snapshot
        self.writes.append((snapshot, len(samples)))
        return snapshot


class _Stats:
    """Poller janitor fake. Retention deletes never run in sample-now."""

    async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
        _ = (tenant_id, cutoff)
        return 0


def _snapshot(tenant_id: str = "Apple-billing", datasource_id: str = "billing-db") -> StoredCatalog:
    """One oracle snapshot with a countable table and no folded windows yet."""
    now = datetime.now(UTC)
    tables = reflect_to_tables([ReflectedTable(name="orders", schema_name="billing")], "shop")
    return StoredCatalog(
        tenant_id=tenant_id,
        datasource_id=datasource_id,
        dialect=DatabaseDialect.ORACLE,
        fingerprint="fp",
        tables=tables,
        reflected_at=now,
        checked_at=now,
    )


def _hot_snapshot(
    tenant_id: str = "Apple-billing", datasource_id: str = "billing-db"
) -> StoredCatalog:
    """One snapshot whose folded windows clear the hot floor."""
    snapshot = _snapshot(tenant_id, datasource_id)
    return snapshot.model_copy(
        update={
            "windows": {
                "billing.orders": TableWindowFold(
                    last_count=1000, last_ts=datetime.now(UTC), v_24h=5.0
                )
            }
        }
    )


def _poller_deps(client: TestClient, snapshots: _Snapshots) -> PollerDeps:
    """Sample-now wiring over the same fakes the routes already use."""
    operator = client.app.state.operator_services
    return PollerDeps(
        tenants=operator.tenants,
        datasources=operator.datasources,
        credentials=operator.credentials,
        snapshots=snapshots,
        stats=_Stats(),
        signals=ScriptedDatasourceSignals(),
        verifier=operator.datasources,
    )


def _define_oracle(client: TestClient, datasource_id: str = "billing-db") -> str:
    """Store one oracle definition; returns the tenant datasource base path."""
    import asyncio

    asyncio.run(
        client.app.state.operator_services.credentials.put(
            "Apple-billing",
            "ora-ro",
            "db",
            b"oracle+oracledb://ora_ro:s3cret@db.internal:1575/svc",
            (),
        )
    )
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(
        base,
        json={"datasource_id": datasource_id, "dialect": "oracle", "credential": "ora-ro"},
    )
    assert created.status_code == 201, created.text
    return base


def test_datasource_signals_degrades_empty_when_unwired() -> None:
    """No reader on the bundle reads as no liveness, never an error."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(base, json={"datasource_id": "billing-db", "credential": "billing-ro"})
    assert created.status_code == 201, created.text
    seen = client.get(f"{base}/signals")
    assert seen.status_code == 200, seen.text
    assert seen.json() == {"tenant_id": "Apple-billing", "signals": []}


def test_datasource_signals_reports_verified_and_hot() -> None:
    """The shared reader serves the same verified/hot the agent loop consumes."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(base, json={"datasource_id": "billing-db", "credential": "billing-ro"})
    assert created.status_code == 201, created.text
    signals = ScriptedDatasourceSignals()
    signals.seed("billing-db", DatasourceRouteSignals(verified=True))
    services = client.app.state.services
    client.app.state.services = dataclasses.replace(
        services,
        datasource_signals=DbDatasourceSignalsReader(signals, _Snapshots([_hot_snapshot()])),
    )
    seen = client.get(f"{base}/signals")
    assert seen.status_code == 200, seen.text
    assert seen.json() == {
        "tenant_id": "Apple-billing",
        "signals": [
            {
                "datasource_id": "billing-db",
                "verified": True,
                "hot": True,
                "reasons": ["verified", "hot"],
            }
        ],
    }


def test_datasource_signals_members_read_ghosts_404() -> None:
    """Members read liveness; foreign tenants 404 like every other tenant read."""
    client = _catalog_client()
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    assert member.get(f"{base}/signals").status_code == 200
    ghost = client.get("/v1/operator/op-1/tenants/Apple-ghost/datasources/signals")
    assert ghost.status_code == 404


def test_sample_now_needs_poller_wiring() -> None:
    """Without poller deps on app state the route fails closed, never samples."""
    client = _catalog_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    created = client.post(base, json={"datasource_id": "billing-db", "credential": "billing-ro"})
    assert created.status_code == 201, created.text
    refused = client.post(f"{base}/billing-db/sample")
    assert refused.status_code == 503


def test_sample_now_reports_skipped_no_snapshot() -> None:
    """A fresh datasource names the missing snapshot; verify-first guidance, no write."""
    client = _catalog_client()
    base = _define_oracle(client)
    snapshots = _Snapshots()
    client.app.state.poller_deps = _poller_deps(client, snapshots)
    sampled = client.post(f"{base}/billing-db/sample")
    assert sampled.status_code == 200, sampled.text
    assert sampled.json() == {
        "tenant_id": "Apple-billing",
        "datasource_id": "billing-db",
        "decision": "skipped:no-snapshot",
        "samples": 0,
    }
    assert snapshots.writes == []


def test_sample_now_samples_oracle_and_dual_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The happy path reuses the poll tick read and stores samples plus windows."""
    import inquest.operator.poller as poller

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    client = _catalog_client()
    base = _define_oracle(client)
    snapshots = _Snapshots([_snapshot()])
    client.app.state.poller_deps = _poller_deps(client, snapshots)
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    sampled = client.post(f"{base}/billing-db/sample")
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["decision"] == "sampled"
    assert sampled.json()["samples"] == 1
    assert len(snapshots.writes) == 1


def test_sample_now_failed_auth_unverifies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirmed auth-death un-verifies the flag; the UI reads credential-dead."""

    class _AuthDeathError(Exception):
        code = 1017

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        raise _AuthDeathError("ORA-01017: invalid username/password")

    client = _catalog_client()
    base = _define_oracle(client)
    snapshots = _Snapshots([_snapshot()])
    client.app.state.poller_deps = _poller_deps(client, snapshots)
    monkeypatch.setattr("inquest.operator.poller.reflect_oracle_sync", _fake)
    sampled = client.post(f"{base}/billing-db/sample")
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["decision"] == "failed:auth"
    fetched = client.get(f"{base}/billing-db")
    assert fetched.json()["verified"] is False


def test_sample_now_refuses_unknown_and_members() -> None:
    """Unknown datasources 404; members read but never trigger sampling."""
    client, _ = _bound_client()
    base = "/v1/operator/op-1/tenants/Apple-billing/datasources"
    assert client.post(f"{base}/ghost-db/sample").status_code == 404
    _mkuser(client, "u-9", granter="op-1", is_admin="member")
    member = _tenant_client(client, "u-9")
    created = client.post(base, json={"datasource_id": "billing-db", "credential": "billing-ro"})
    assert created.status_code == 201, created.text
    assert member.post(f"{base}/billing-db/sample").status_code == 403
