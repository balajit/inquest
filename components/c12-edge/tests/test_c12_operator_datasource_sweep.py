"""C12 operator routes: datasource sweep handles, single-flight, and polling over fakes."""

from __future__ import annotations

import asyncio
import time as _time
from datetime import UTC, datetime

from operator_harness import _bound_client

from inquest.code_intel.model import TableRef, TableSchema
from inquest.edge.deps import EdgeServices
from inquest.operator.sweep import (
    DatasourceSweepRun,
    register_sweep_task,
    run_datasource_sweep,
    start_sweep_record,
)
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseCatalogResult,
    DatabaseDialect,
    DatasourceRef,
    TableOutcome,
)


def _define(client: object, datasource_id: str) -> str:
    """Store one shared definition; returns the tenant datasource base path."""
    base = "/v1/operator/op-1/tenants/acme-billing/datasources"
    created = client.post(  # type: ignore[union-attr]
        base,
        json={"datasource_id": datasource_id, "credential": "db-readonly", "schemas": ["billing"]},
    )
    assert created.status_code == 201, created.text
    return base


def _verify(client: object, base: str, datasource_id: str) -> dict[str, object]:
    """Verify one definition; returns the read body. Sweep is a separate submit."""
    verified = client.post(  # type: ignore[union-attr]
        f"{base}/verify", json={"datasource_id": datasource_id}
    )
    assert verified.status_code == 200, verified.text
    return verified.json()  # type: ignore[no-any-return]


def _sweep(client: object, base: str, datasource_id: str, expect: int = 202) -> dict[str, object]:
    """Submit one estate sweep; returns the run key at once."""
    submitted = client.post(f"{base}/{datasource_id}/sweep")  # type: ignore[union-attr]
    assert submitted.status_code == expect, submitted.text
    return submitted.json()  # type: ignore[no-any-return]


def _poll_sweep(client: object, run_id: str, tries: int = 200) -> dict[str, object]:
    """Poll one run to a terminal state. Done and failed both stop the poll."""
    for _ in range(tries):
        status = client.get(  # type: ignore[union-attr]
            f"/v1/operator/op-1/tenants/acme-billing/datasources/sweeps/{run_id}"
        )
        assert status.status_code == 200, status.text
        body = status.json()
        if body["state"] in ("done", "failed"):
            return body
        _time.sleep(0.05)
    raise AssertionError("sweep never reached a terminal state")


def test_verify_then_sweep_submit_polls_to_done() -> None:
    """Verify proves the connection; the sweep submit returns the run key at once."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    base = _define(client, "billing-db")
    body = _verify(client, base, "billing-db")
    assert body["verified"] is True
    assert body["sweep_state"]["state"] == "idle"
    handle = _sweep(client, base, "billing-db")
    assert handle["run_id"] != ""
    assert handle["state"] in ("running", "done")
    final = _poll_sweep(client, handle["run_id"])
    assert final["state"] == "done"
    assert final["progress"] == {"done": 2, "total": 2}
    assert final["complete"] is True
    assert final["truncated"] is False
    fetched = client.get(f"{base}/billing-db")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["verified"] is True
    assert fetched.json()["sweep_state"]["run_id"] == handle["run_id"]
    listed = client.get(base)
    assert listed.status_code == 200, listed.text
    rows = {row["datasource_id"]: row for row in listed.json()}
    assert rows["billing-db"]["sweep_state"]["run_id"] == handle["run_id"]


class _SlowCatalog:
    """Catalog double that holds the sweep running so single-flight is observable."""

    def __init__(self) -> None:
        self.calls = 0

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Sleep through the second trigger, then answer empty."""
        self.calls += 1
        await asyncio.sleep(3)
        return DatabaseCatalogResult(
            tables=(), dialect=request.source.dialect, reflected_at=datetime.now(UTC)
        )


def test_second_trigger_returns_same_run() -> None:
    """A sweep submit while one runs returns the existing run; one capture total."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    services = client.app.state.services
    slow = _SlowCatalog()
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=slow,
        evidence=services.evidence,
        checkout_root=services.checkout_root,
    )
    base = _define(client, "slow-db")
    _verify(client, base, "slow-db")
    first = _sweep(client, base, "slow-db")
    second = _sweep(client, base, "slow-db")
    assert first["run_id"] != ""
    assert second["run_id"] == first["run_id"]
    final = _poll_sweep(client, first["run_id"])
    assert final["state"] == "done"
    third = _sweep(client, base, "slow-db")
    assert third["run_id"] != first["run_id"]
    _poll_sweep(client, third["run_id"])
    assert slow.calls == 2


class _BrokenCatalog:
    """Catalog double that always refuses, proving failure never un-verifies."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Fail every sweep with a named reason."""
        raise RuntimeError("reflection refused: gone")


def test_failed_sweep_leaves_verified_true() -> None:
    """A failed sweep marks the run failed with reason; verified stays true."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    services = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=_BrokenCatalog(),
        evidence=services.evidence,
        checkout_root=services.checkout_root,
    )
    base = _define(client, "brittle-db")
    body = _verify(client, base, "brittle-db")
    assert body["verified"] is True
    handle = _sweep(client, base, "brittle-db")
    final = _poll_sweep(client, handle["run_id"])
    assert final["state"] == "failed"
    assert final["detail"] == "catalog capture failed"
    fetched = client.get(f"{base}/brittle-db")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["verified"] is True
    assert fetched.json()["sweep_state"]["state"] == "failed"


def test_sweep_submit_refuses_unverified_datasource() -> None:
    """Sweep without a passing verify refuses instead of burning a reflection."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    base = _define(client, "fresh-db")
    refused = client.post(f"{base}/fresh-db/sweep")
    assert refused.status_code == 400
    assert "not verified" in refused.json()["error"]


def test_sweep_submit_unknown_datasource_is_404() -> None:
    """Sweep of an undefined datasource 404s naming it."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    base = _define(client, "billing-db")
    ghost = client.post(f"{base}/ghost-db/sweep")
    assert ghost.status_code == 404


def test_sweep_poll_is_tenant_scoped() -> None:
    """Foreign-tenant and unknown run ids 404; idle reads before any verify."""
    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    base = _define(client, "scoped-db")
    idle = client.get(f"{base}/scoped-db")
    assert idle.status_code == 200, idle.text
    assert idle.json()["sweep_state"]["state"] == "idle"
    assert idle.json()["sweep_state"]["run_id"] == ""
    _verify(client, base, "scoped-db")
    run_id = _sweep(client, base, "scoped-db")["run_id"]
    created = client.post(
        "/v1/operator/op-1/tenants", json={"entered": "other", "display_name": "Other"}
    )
    assert created.status_code == 201, created.text
    foreign = client.get(f"/v1/operator/op-1/tenants/acme-other/datasources/sweeps/{run_id}")
    assert foreign.status_code == 404
    ghost = client.get("/v1/operator/op-1/tenants/acme-billing/datasources/sweeps/does-not-exist")
    assert ghost.status_code == 404


class _HangingCatalog:
    """Catalog double that never answers, so the driver cancels the sweep."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Sleep past every budget; cancellation is the only way out."""
        await asyncio.sleep(30)
        raise AssertionError("unreachable")


def test_configuration_change_supersedes_running_sweep() -> None:
    """A new configuration gets a new handle and cancels the stale worker."""

    async def _drive() -> tuple[str, str, str]:
        run, fresh = start_sweep_record("t", "shop", "old-config")
        assert fresh is True
        request = DatabaseCatalogRequest(
            tenant_id="t",
            source=DatasourceRef(
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn="postgresql+asyncpg://u:p@db.internal/db",
            ),
            force_refresh=True,
        )
        task = asyncio.create_task(
            run_datasource_sweep(run=run, catalog=_HangingCatalog(), request=request)  # type: ignore[arg-type]
        )
        register_sweep_task(run.run_id, task)
        await asyncio.sleep(0)
        replacement, replacement_fresh = start_sweep_record("t", "shop", "new-config")
        assert replacement_fresh is True
        assert replacement.run_id != run.run_id
        assert run.detail == "sweep superseded by datasource change"
        try:
            await task
        except asyncio.CancelledError:
            pass
        return run.state, run.detail, replacement.state

    state, detail, replacement_state = asyncio.run(_drive())
    assert state == "failed"
    assert detail == "sweep superseded by datasource change"
    assert replacement_state == "running"


def test_cancelled_sweep_marks_run_failed() -> None:
    """Cancellation marks the run failed instead of sticking it in running."""
    from pydantic import SecretStr

    async def _drive() -> tuple[str, str]:
        run, fresh = start_sweep_record("t", "cancel-db")
        assert fresh is True
        request = DatabaseCatalogRequest(
            tenant_id="t",
            source=DatasourceRef(
                datasource_id="cancel-db",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn=SecretStr("postgresql+asyncpg://u:p@db.internal/db"),
            ),
            force_refresh=True,
        )
        worker = run_datasource_sweep(run=run, catalog=_HangingCatalog(), request=request)  # type: ignore[arg-type]
        try:
            await asyncio.wait_for(worker, 0.05)
        except TimeoutError:
            pass
        return run.state, run.detail

    state, detail = asyncio.run(_drive())
    assert state == "failed"
    assert detail == "sweep cancelled"


def test_superseded_run_keeps_reason_on_late_completion() -> None:
    """A stale worker finishing after supersede never overwrites the terminal reason."""

    class _DoneCatalog:
        async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
            """Answer one table; the caller already superseded this run."""
            return DatabaseCatalogResult(
                tables=(),
                dialect=request.source.dialect,
                reflected_at=datetime.now(UTC),
            )

    async def _drive() -> tuple[str, str]:
        run, _ = start_sweep_record("t", "stale-db", "old-config")
        replacement, _ = start_sweep_record("t", "stale-db", "new-config")
        assert replacement.run_id != run.run_id
        assert run.detail == "sweep superseded by datasource change"
        request = DatabaseCatalogRequest(
            tenant_id="t",
            source=DatasourceRef(
                datasource_id="stale-db",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn="postgresql+asyncpg://u:p@db.internal/db",
            ),
            force_refresh=True,
        )
        await run_datasource_sweep(run=run, catalog=_DoneCatalog(), request=request)  # type: ignore[arg-type]
        return run.state, run.detail

    state, detail = asyncio.run(_drive())
    assert state == "failed"
    assert detail == "sweep superseded by datasource change"


class _RecordingCatalog:
    """Catalog double that keeps the last request and answers one table."""

    def __init__(self) -> None:
        self.request: DatabaseCatalogRequest | None = None

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """Record the request; answer one table in the requested namespace."""
        self.request = request
        schema = request.source.namespace or "billing"
        table = TableSchema(
            table_ref=TableRef(datasource_id="scoped-db", schema_name=schema, table_name="orders")
        )
        return DatabaseCatalogResult(
            tables=(table,), dialect=request.source.dialect, reflected_at=datetime.now(UTC)
        )


def test_scoped_sweep_issues_grant_and_namespaces_capture() -> None:
    """One approved schema becomes the capture namespace plus a lapsing grant."""
    from tests.doubles import AllowAllGrants

    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="scoped-db"
    )
    issued = AllowAllGrants()
    recording = _RecordingCatalog()
    services = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=recording,
        evidence=services.evidence,
        checkout_root=services.checkout_root,
        grants=issued,
    )
    base = _define(client, "scoped-db")
    _verify(client, base, "scoped-db")
    handle = _sweep(client, base, "scoped-db")
    assert issued.issued != []
    grant = issued.issued[0]
    assert grant.capability == "db.read"
    assert grant.datasource_id == "scoped-db"
    assert grant.resource == "*"
    assert grant.valid_until is not None
    assert recording.request is not None
    assert recording.request.source.namespace == "billing"
    final = _poll_sweep(client, handle["run_id"])
    assert final["state"] == "done"


def test_unscoped_sweep_issues_no_grant() -> None:
    """A row with no approved scope gets no grant; the gate decides as before."""
    from tests.doubles import AllowAllGrants

    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="bare-db"
    )
    issued = AllowAllGrants()
    services = client.app.state.services
    client.app.state.services = EdgeServices(
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=services.catalog,
        evidence=services.evidence,
        checkout_root=services.checkout_root,
        grants=issued,
    )
    created = client.post(
        "/v1/operator/op-1/tenants/acme-billing/datasources",
        json={"datasource_id": "bare-db", "credential": "db-readonly"},
    )
    assert created.status_code == 201, created.text
    _verify(client, "/v1/operator/op-1/tenants/acme-billing/datasources", "bare-db")
    handle = _sweep(client, "/v1/operator/op-1/tenants/acme-billing/datasources", "bare-db")
    assert issued.issued == []
    final = _poll_sweep(client, handle["run_id"])
    assert final["state"] == "done"


def test_completed_sweep_records_owners_and_outcomes() -> None:
    """A done sweep reports per-schema progress and non-ok outcome counts."""

    class _OutcomeCatalog:
        async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
            """Two schemas plus one guarded table."""
            _ = request
            tables = (
                TableSchema(
                    table_ref=TableRef(
                        datasource_id="shop", schema_name="billing", table_name="orders"
                    )
                ),
                TableSchema(
                    table_ref=TableRef(
                        datasource_id="shop", schema_name="archive", table_name="orders"
                    )
                ),
            )
            return DatabaseCatalogResult(
                tables=tables,
                dialect=DatabaseDialect.POSTGRESQL,
                reflected_at=datetime.now(UTC),
                outcomes={"archive.orders": TableOutcome.GUARDED},
            )

    async def _drive() -> DatasourceSweepRun:
        run, _ = start_sweep_record("t", "progress-db", "config-1")
        request = DatabaseCatalogRequest(
            tenant_id="t",
            source=DatasourceRef(
                datasource_id="progress-db",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn="postgresql+asyncpg://u:p@db.internal/db",
            ),
            force_refresh=True,
        )
        await run_datasource_sweep(run=run, catalog=_OutcomeCatalog(), request=request)  # type: ignore[arg-type]
        return run

    run = asyncio.run(_drive())
    assert run.state == "done"
    assert run.tables_swept == 2
    assert run.owners_done == 2
    assert run.owners_total == 2
    assert run.detail == "1 tables with non-ok outcomes"


def _wired_client(client: object, catalog: object, failures: object) -> None:
    """Swap the edge bundle for a scripted catalog plus a failure ledger."""
    services = client.app.state.services  # type: ignore[union-attr]
    client.app.state.services = EdgeServices(  # type: ignore[union-attr]
        code_search=services.code_search,
        log_search=services.log_search,
        catalog=catalog,
        evidence=services.evidence,
        checkout_root=services.checkout_root,
        failures=failures,
    )


class _FailingCatalog:
    """Catalog double returning one failure alongside one good table."""

    async def capture(self, request: DatabaseCatalogRequest) -> DatabaseCatalogResult:
        """One swept table, one refused table, ledger-style."""
        from inquest.runtime.db import FailureStage, TableFailure

        _ = request
        tables = (TableSchema(table_ref=TableRef(datasource_id="billing-db", table_name="orders")),)
        return DatabaseCatalogResult(
            tables=tables,
            dialect=DatabaseDialect.POSTGRESQL,
            reflected_at=datetime.now(UTC),
            outcomes={"customers": TableOutcome.REFUSED},
            failures=(
                TableFailure(
                    tenant_id=request.tenant_id,
                    datasource_id="billing-db",
                    qualified_key="customers",
                    stage=FailureStage.GRANT_ADMIT,
                    outcome=TableOutcome.REFUSED,
                    reason="no_match",
                    first_run_id=request.run_id,
                    last_run_id=request.run_id,
                ),
            ),
        )


def test_sweep_reports_failed_tables_and_lists_them() -> None:
    """Failed tables surface on status; the ledger endpoint lists persisted rows."""
    from inquest.runtime.db import FailureStage, TableFailure
    from tests.doubles import ScriptedTableFailures

    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    ledger = ScriptedTableFailures()
    _wired_client(client, _FailingCatalog(), ledger)
    base = _define(client, "billing-db")
    _verify(client, base, "billing-db")
    handle = _sweep(client, base, "billing-db")
    final = _poll_sweep(client, handle["run_id"])
    assert final["state"] == "done"
    assert final["failed_tables"] == 1
    assert "1 tables failed" in final["detail"]
    # The double bypasses capture, so the ledger starts empty; seed one row
    # the way capture would persist it, then list.
    asyncio.run(
        ledger.record_batch(
            (
                TableFailure(
                    tenant_id="acme-billing",
                    datasource_id="billing-db",
                    qualified_key="customers",
                    stage=FailureStage.GRANT_ADMIT,
                    outcome=TableOutcome.REFUSED,
                    reason="no_match",
                    first_run_id=handle["run_id"],
                    last_run_id=handle["run_id"],
                ),
            )
        )
    )
    listed = client.get(f"{base}/billing-db/failures")  # type: ignore[union-attr]
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["counts"] == {"grant-admit:refused": 1}
    assert [f["qualified_key"] for f in body["failures"]] == ["customers"]


def test_retry_failures_without_unresolved_400s() -> None:
    """A failures-only retry with an empty ledger refuses instead of sweeping."""
    from tests.doubles import ScriptedTableFailures

    client, _ = _bound_client(
        tenant_id="acme-billing", credential_name="db-readonly", datasource_id="billing-db"
    )
    _wired_client(client, _FailingCatalog(), ScriptedTableFailures())
    base = _define(client, "billing-db")
    _verify(client, base, "billing-db")
    retry = client.post(f"{base}/billing-db/sweep?retry_failures=true")  # type: ignore[union-attr]
    assert retry.status_code == 400, retry.text
    assert "no unresolved failures" in retry.text
