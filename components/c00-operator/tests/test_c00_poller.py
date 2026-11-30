"""C00 poller tests: skip rules, folding, and dual-write over scripted deps."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from inquest.operator.datasources import TenantDatasource
from inquest.operator.model import Tenant
from inquest.operator.poller import (
    ConfigJanitor,
    PollerDeps,
    PollTarget,
    _fold_tick,
    plan_poll,
    run_poll_tick,
    sample_target,
)
from inquest.routing.model import DatasourceRouteSignals
from inquest.runtime.db import (
    DatabaseDialect,
    DatasourceRef,
    ReflectedTable,
    StoredCatalog,
    TableOutcome,
    TableSample,
    TableWindowFold,
    countable_keys,
    reflect_to_tables,
)
from tests.doubles.routing_ports import ScriptedDatasourceSignals


class _Tenants:
    def __init__(self, tenants: list[Tenant]) -> None:
        self.rows = {row.tenant_id: row for row in tenants}

    async def list_all(self) -> list[Tenant]:
        return sorted(self.rows.values(), key=lambda row: row.tenant_id)


class _Datasources:
    def __init__(self, rows: list[TenantDatasource]) -> None:
        self.rows = {(row.tenant_id, row.datasource_id): row for row in rows}
        self.flips: list[tuple[str, str, bool]] = []

    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        return self.rows.get((tenant_id, datasource_id))

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        return sorted(
            (row for (tid, _), row in self.rows.items() if tid == tenant_id),
            key=lambda row: row.datasource_id,
        )

    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        row = self.rows.get((tenant_id, datasource_id))
        if row is None:
            return None
        updated = row.model_copy(update={"verified": verified})
        self.rows[(tenant_id, datasource_id)] = updated
        self.flips.append((tenant_id, datasource_id, verified))
        return updated


class _Credentials:
    def __init__(self, secrets: dict[tuple[str, str], bytes]) -> None:
        self.secrets = secrets

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        return self.secrets.get((tenant_id, name))


class _Snapshots:
    def __init__(self, rows: list[StoredCatalog]) -> None:
        self.rows = {(row.tenant_id, row.datasource_id): row for row in rows}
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
    def __init__(self, fail: bool = False) -> None:
        self.cutoffs: list[tuple[str, datetime]] = []
        self.fail = fail

    async def delete_older_than(self, tenant_id: str, cutoff: datetime) -> int:
        if self.fail:
            raise RuntimeError("janitor gone")
        self.cutoffs.append((tenant_id, cutoff))
        return 0


def _entry(**overrides: object) -> TenantDatasource:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": "oracle",
        "credential": "ro",
        "verified": True,
    }
    fields.update(overrides)
    return TenantDatasource(**fields)  # type: ignore[arg-type]


def _snapshot(**overrides: object) -> StoredCatalog:
    now = datetime.now(UTC)
    tables = reflect_to_tables([ReflectedTable(name="orders", schema_name="billing")], "shop")
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": DatabaseDialect.ORACLE,
        "fingerprint": "fp",
        "tables": tables,
        "counts": {},
        "counts_at": None,
        "outcomes": {},
        "missing_fk_targets": (),
        "windows": {},
        "reflected_at": now,
        "checked_at": now,
    }
    fields.update(overrides)
    return StoredCatalog(**fields)  # type: ignore[arg-type]


def _deps(
    tenants: list[Tenant] | None = None,
    datasources: list[TenantDatasource] | None = None,
    secrets: dict[tuple[str, str], bytes] | None = None,
    snapshots: list[StoredCatalog] | None = None,
) -> tuple[PollerDeps, _Snapshots, _Stats]:
    snapshots_fake = _Snapshots(snapshots or [])
    stats_fake = _Stats()
    datasources_fake = _Datasources(datasources if datasources is not None else [_entry()])
    deps = PollerDeps(
        tenants=_Tenants(
            tenants if tenants is not None else [Tenant(tenant_id="t", operator_id="op")]
        ),
        datasources=datasources_fake,
        credentials=_Credentials(secrets if secrets is not None else {("t", "ro"): b"secret"}),
        snapshots=snapshots_fake,
        stats=stats_fake,
        signals=ScriptedDatasourceSignals(),
        verifier=datasources_fake,
    )
    return deps, snapshots_fake, stats_fake


def _target(dialect: DatabaseDialect = DatabaseDialect.ORACLE) -> PollTarget:
    return PollTarget(
        tenant_id="t",
        datasource_id="shop",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=dialect,
            dsn=SecretStr("oracle+oracledb://u:p@db.internal/svc"),
        ),
    )


def test_plan_poll_orders_skip_rules() -> None:
    """Opt-out beats running sweeps beats missing snapshots beats dialect."""
    assert plan_poll(disabled=False, sweep_running=False, snapshot_present=True, oracle=True) == (
        "sampled"
    )
    assert (
        plan_poll(
            disabled=False, sweep_running=False, snapshot_present=True, oracle=False, postgres=True
        )
        == "sampled"
    )
    assert (
        plan_poll(disabled=True, sweep_running=True, snapshot_present=False, oracle=False)
        == "skipped:disabled"
    )
    assert (
        plan_poll(disabled=False, sweep_running=True, snapshot_present=False, oracle=False)
        == "skipped:sweep-running"
    )
    assert (
        plan_poll(disabled=False, sweep_running=False, snapshot_present=False, oracle=False)
        == "skipped:no-snapshot"
    )
    assert (
        plan_poll(disabled=False, sweep_running=False, snapshot_present=True, oracle=False)
        == "skipped:unsupported-dialect"
    )


def test_countable_keys_skip_views_marked_skipped() -> None:
    """Stored SKIPPED outcomes stay out of the poll allowlist."""
    tables = reflect_to_tables(
        [
            ReflectedTable(name="orders", schema_name="billing"),
            ReflectedTable(name="v_orders", schema_name="billing"),
        ],
        "shop",
    )
    snapshot = _snapshot(tables=tables, outcomes={"billing.v_orders": TableOutcome.SKIPPED})
    assert countable_keys(snapshot) == ("billing.orders",)


def test_fold_tick_records_samples_and_clears_stale_outcomes() -> None:
    """Fresh OK samples update counts and windows and drop old trend outcomes."""
    now = datetime.now(UTC)
    snapshot = _snapshot(
        counts={"billing.orders": 5},
        outcomes={"billing.orders": TableOutcome.TIMEOUT},
    )
    reflected = [
        ReflectedTable(name="orders", schema_name="billing", row_count=9, outcome=TableOutcome.OK)
    ]
    updated, samples = _fold_tick(snapshot, reflected, now)
    assert len(samples) == 1
    assert samples[0].row_count == 9
    assert samples[0].source == "count"
    assert updated.counts == {"billing.orders": 9}
    assert updated.counts_at == now
    assert updated.outcomes == {}
    assert updated.trend_outcomes == {}
    assert updated.windows["billing.orders"].last_count == 9
    assert updated.reflected_at == snapshot.reflected_at


def test_fold_tick_keeps_last_good_signals_when_nothing_samples() -> None:
    """Guarded reads record their outcome; counts and counts_at stay put."""
    now = datetime.now(UTC)
    before = datetime(2026, 11, 7, tzinfo=UTC)
    snapshot = _snapshot(counts={"billing.orders": 5}, counts_at=before)
    reflected = [
        ReflectedTable(
            name="orders", schema_name="billing", row_count=None, outcome=TableOutcome.TIMEOUT
        )
    ]
    updated, samples = _fold_tick(snapshot, reflected, now)
    assert samples == []
    assert updated.counts == {"billing.orders": 5}
    assert updated.counts_at == before
    assert updated.outcomes == {"billing.orders": TableOutcome.TIMEOUT}
    assert updated.trend_outcomes == {}


def test_fold_tick_maps_cliffs_to_reload_suspected() -> None:
    """A halved count folds zeroed windows and names the reload."""
    now = datetime.now(UTC)
    snapshot = _snapshot(
        windows={
            "billing.orders": TableWindowFold(
                last_count=1000, last_ts=datetime(2026, 11, 7, tzinfo=UTC)
            )
        }
    )
    reflected = [ReflectedTable(name="orders", schema_name="billing", row_count=100)]
    updated, samples = _fold_tick(snapshot, reflected, now)
    assert len(samples) == 1
    assert updated.outcomes == {}
    assert updated.trend_outcomes == {"billing.orders": TableOutcome.RELOAD_SUSPECTED}
    assert updated.windows["billing.orders"].v_1h == 0.0


def test_fold_tick_keeps_guard_and_trend_maps_separate() -> None:
    """One writer per map: a guarded read and a shrinking trend coexist."""
    now = datetime.now(UTC)
    snapshot = _snapshot(
        windows={
            "billing.orders": TableWindowFold(
                last_count=1000, last_ts=datetime(2026, 11, 7, tzinfo=UTC)
            )
        }
    )
    reflected = [
        ReflectedTable(
            name="orders", schema_name="billing", row_count=900, outcome=TableOutcome.GUARDED
        )
    ]
    updated, samples = _fold_tick(snapshot, reflected, now)
    assert len(samples) == 1
    assert updated.outcomes == {"billing.orders": TableOutcome.GUARDED}
    assert updated.trend_outcomes == {"billing.orders": TableOutcome.CHURN}


def test_sample_target_samples_oracle_and_dual_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The happy path samples one table and stores samples plus windows."""
    import inquest.operator.poller as poller

    seen: list[object] = []

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        seen.append(allowlist)
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    deps, snapshots, _ = _deps(snapshots=[_snapshot()])
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "sampled"
    assert result.samples == 1
    assert seen == [("billing.orders",)]
    assert len(snapshots.writes) == 1
    stored, count = snapshots.writes[0]
    assert count == 1
    assert stored.counts == {"billing.orders": 10}
    assert stored.windows["billing.orders"].last_count == 10


def test_sample_target_skips_running_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A running sweep wins over sampling; nothing writes."""
    import inquest.operator.poller as poller
    from inquest.operator.sweep import cancel_sweep, start_sweep_record

    def _boom(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        raise AssertionError("reflect must not run under a sweep")

    deps, snapshots, _ = _deps(snapshots=[_snapshot()])
    monkeypatch.setattr(poller, "reflect_oracle_sync", _boom)
    run, fresh = start_sweep_record("t", "shop")
    assert fresh is True
    try:
        result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    finally:
        cancel_sweep("t", "shop")
    assert result.decision == "skipped:sweep-running"
    assert snapshots.writes == []


def test_sample_target_skips_missing_snapshot_and_dialect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No snapshot means nothing to fold; Postgres counts through its own path."""
    import inquest.runtime.db as db

    deps, snapshots, _ = _deps(snapshots=[])
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "skipped:no-snapshot"
    assert snapshots.writes == []

    async def _counts(source: object, keys: object, **kwargs: object) -> list[ReflectedTable]:
        return [
            ReflectedTable(name="orders", schema_name="billing", row_count=9),
        ]

    monkeypatch.setattr(db, "reflect_postgres_counts", _counts)
    pg_snapshot = _snapshot(dialect=DatabaseDialect.POSTGRESQL)
    deps, snapshots, _ = _deps(snapshots=[pg_snapshot])
    result = asyncio.run(
        sample_target(deps, _target(DatabaseDialect.POSTGRESQL), datetime.now(UTC))
    )
    assert result.decision == "sampled"
    assert result.samples == 1
    assert len(snapshots.writes) == 1


def test_sample_target_failure_is_loud_and_keeps_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reflect failures report failed:reflect; the verified flag never moves."""
    import inquest.operator.poller as poller

    def _boom(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        raise RuntimeError("oracle gone")

    rows = [_entry()]
    deps, snapshots, _ = _deps(datasources=rows, snapshots=[_snapshot()])
    monkeypatch.setattr(poller, "reflect_oracle_sync", _boom)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "failed:reflect"
    assert snapshots.writes == []
    assert rows[0].verified is True


def test_run_poll_tick_enrolls_only_verified_opted_in_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unverified and opted-out datasources never reach sampling."""
    import inquest.operator.poller as poller

    def _boom(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        raise AssertionError("no target should sample")

    tenants = [Tenant(tenant_id="t", operator_id="op")]
    datasources = [
        _entry(datasource_id="unverified", verified=False),
        _entry(datasource_id="opted-out", stats_polling_disabled=True),
    ]
    deps, snapshots, stats = _deps(
        tenants=tenants, datasources=datasources, snapshots=[_snapshot()]
    )
    monkeypatch.setattr(poller, "reflect_oracle_sync", _boom)
    report = asyncio.run(run_poll_tick(deps, datetime.now(UTC)))
    assert report.targets == ()
    assert [cutoff[0] for cutoff in stats.cutoffs] == ["t"]


def test_sample_target_rereads_disabled_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An opt-out landing after enrollment still skips; reflect never runs."""
    import inquest.operator.poller as poller

    def _boom(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        raise AssertionError("reflect must not run for an opted-out target")

    deps, snapshots, _ = _deps(
        datasources=[_entry(stats_polling_disabled=True)], snapshots=[_snapshot()]
    )
    monkeypatch.setattr(poller, "reflect_oracle_sync", _boom)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "skipped:disabled"
    assert snapshots.writes == []


def test_sample_target_skips_deleted_datasource() -> None:
    """A definition deleted after enrollment reports gone, not failed."""
    deps, snapshots, _ = _deps(datasources=[], snapshots=[_snapshot()])
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "skipped:deleted"
    assert snapshots.writes == []


def test_poll_tick_maps_snapshot_read_failure_to_failed_tick() -> None:
    """A snapshot read failure is a loud tick failure, not a skip."""

    class _BombSnapshots(_Snapshots):
        async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
            raise RuntimeError("snapshot gone")

    deps, _, _ = _deps(snapshots=[_snapshot()])
    deps = PollerDeps(
        tenants=deps.tenants,
        datasources=deps.datasources,
        credentials=deps.credentials,
        snapshots=_BombSnapshots([_snapshot()]),
        stats=deps.stats,
        signals=deps.signals,
        verifier=deps.verifier,
    )
    report = asyncio.run(run_poll_tick(deps, datetime.now(UTC)))
    assert [result.decision for result in report.targets] == ["failed:tick"]


def test_run_poll_tick_reports_despite_janitor_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A janitor failure is loud but never loses the tick report."""
    import inquest.operator.poller as poller

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    deps, snapshots, stats = _deps(snapshots=[_snapshot()])
    stats.fail = True
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    report = asyncio.run(run_poll_tick(deps, datetime.now(UTC)))
    assert [result.decision for result in report.targets] == ["sampled"]
    assert snapshots.writes != []


def test_enroll_skips_missing_and_unknown_credentials() -> None:
    """Verified rows without a resolvable secret never become targets."""
    tenants = [Tenant(tenant_id="t", operator_id="op")]
    datasources = [
        _entry(datasource_id="no-cred", credential=""),
        _entry(datasource_id="ghost-cred", credential="ghost"),
    ]
    deps, _, stats = _deps(tenants=tenants, datasources=datasources, snapshots=[_snapshot()])
    report = asyncio.run(run_poll_tick(deps, datetime.now(UTC)))
    assert report.targets == ()
    assert [cutoff[0] for cutoff in stats.cutoffs] == ["t"]


def test_sample_target_stamps_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sampled tick stamps the signal row; a stamp failure never loses the sample."""
    import inquest.operator.poller as poller

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    deps, _, _ = _deps(snapshots=[_snapshot()])
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "sampled"
    assert deps.signals.marks == [("t", "shop", True)]


def test_sample_target_stamp_failure_keeps_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed stamp logs loud and keeps the dual-write, healing next tick."""
    import inquest.operator.poller as poller

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    async def _bomb(tenant_id: str, datasource_id: str, verified: bool, at: datetime) -> None:
        _ = (tenant_id, datasource_id, verified, at)
        raise RuntimeError("signals gone")

    deps, snapshots, _ = _deps(snapshots=[_snapshot()])
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    monkeypatch.setattr(deps.signals, "amark_verified", _bomb)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "sampled"
    assert len(snapshots.writes) == 1


def test_reconcile_drops_unenrolled_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deleted, unverified, and opted-out rows reconcile away; enrolled rows stay."""
    import inquest.operator.poller as poller

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        return [ReflectedTable(name="orders", schema_name="billing", row_count=10)]

    datasources = [
        _entry(),
        _entry(datasource_id="cold", verified=False),
        _entry(datasource_id="paused", stats_polling_disabled=True),
    ]
    deps, _, _ = _deps(datasources=datasources, snapshots=[_snapshot()])
    assert isinstance(deps.signals, ScriptedDatasourceSignals)
    verified = DatasourceRouteSignals(verified=True)
    deps.signals.seed("shop", verified)
    deps.signals.seed("gone", verified)
    deps.signals.seed("cold", verified)
    deps.signals.seed("paused", verified)
    monkeypatch.setattr(poller, "reflect_oracle_sync", _fake)
    asyncio.run(run_poll_tick(deps, datetime.now(UTC)))
    assert deps.signals.marks[0][:3] == ("t", "shop", True)
    remaining = asyncio.run(deps.signals.alist_sources("t"))
    assert "shop" in remaining
    assert "gone" not in remaining
    assert "cold" not in remaining
    assert "paused" not in remaining


class _AuthDeathError(Exception):
    """Driver-shaped auth failure: oracle_code reads the numeric code."""

    code = 1017


def test_sample_target_flips_verified_on_auth_death(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirmed auth-death un-verifies and unmarks signals; the tick reports failed:auth."""

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        raise _AuthDeathError("ORA-01017: invalid username/password")

    deps, _, _ = _deps(snapshots=[_snapshot()])
    assert isinstance(deps.verifier, _Datasources)
    monkeypatch.setattr("inquest.operator.poller.reflect_oracle_sync", _fake)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "failed:auth"
    assert deps.verifier.flips == [("t", "shop", False)]
    assert deps.signals.marks == [("t", "shop", False)]
    assert asyncio.run(deps.signals.alist_sources("t")) == ("shop",)
    assert asyncio.run(deps.signals.aget("t", "shop")) == (False, None)


def test_sample_target_timeout_never_flips_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeouts and faults degrade without touching the verified flag."""

    def _fake(source: object, allowlist: object, **kwargs: object) -> list[ReflectedTable]:
        _ = (source, allowlist, kwargs)
        raise TimeoutError("slow estate")

    deps, _, _ = _deps(snapshots=[_snapshot()])
    assert isinstance(deps.verifier, _Datasources)
    monkeypatch.setattr("inquest.operator.poller.reflect_oracle_sync", _fake)
    result = asyncio.run(sample_target(deps, _target(), datetime.now(UTC)))
    assert result.decision == "failed:reflect"
    assert deps.verifier.flips == []
    assert deps.signals.marks == []


def test_fold_tick_marks_partition_slice_source() -> None:
    """Partitioned tables sample through recent slices, and the sample says so."""
    from inquest.runtime.db import TablePartition

    now = datetime.now(UTC)
    snapshot = _snapshot()
    reflected = [
        ReflectedTable(
            name="orders",
            schema_name="billing",
            row_count=10,
            partitions=(TablePartition(name="p_newest"),),
        )
    ]
    _, samples = _fold_tick(snapshot, reflected, now)
    assert len(samples) == 1
    assert samples[0].source == "slice"


def test_fold_tick_maps_emptied_table_to_zeroed() -> None:
    """A drop to zero resets windows with the zeroed signal, never reload."""
    now = datetime.now(UTC)
    snapshot = _snapshot(
        windows={
            "billing.orders": TableWindowFold(
                last_count=1000, last_ts=datetime(2026, 11, 7, tzinfo=UTC)
            )
        }
    )
    reflected = [ReflectedTable(name="orders", schema_name="billing", row_count=0)]
    updated, samples = _fold_tick(snapshot, reflected, now)
    assert len(samples) == 1
    assert updated.outcomes == {}
    assert updated.trend_outcomes == {"billing.orders": TableOutcome.ZEROED}
    assert updated.windows["billing.orders"].last_count == 0
    assert updated.windows["billing.orders"].v_1h == 0.0


class _Configs:
    """ConfigJanitor fake. Records sweeps; optionally fails loud."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    async def adelete_expired(self, tenant_id: str, before: datetime) -> int:
        if self.fail:
            raise RuntimeError("config janitor gone")
        self.calls.append(tenant_id)
        return 1


def test_run_poll_tick_sweeps_expired_config_snapshots() -> None:
    """The tick sweeps expired config snapshots per tenant after stats."""
    import dataclasses

    assert isinstance(_Configs(), ConfigJanitor)
    deps, _, _ = _deps()
    configs = _Configs()
    tick_deps = dataclasses.replace(deps, configs=configs)
    asyncio.run(run_poll_tick(tick_deps, datetime.now(UTC)))
    assert configs.calls == ["t"]


def test_run_poll_tick_reports_despite_config_janitor_failure() -> None:
    """A config janitor failure is loud but never loses the tick report."""
    import dataclasses

    deps, _, _ = _deps()
    configs = _Configs(fail=True)
    tick_deps = dataclasses.replace(deps, configs=configs)
    report = asyncio.run(run_poll_tick(tick_deps, datetime.now(UTC)))
    assert [result.decision for result in report.targets] == ["skipped:no-snapshot"]
