"""C06 catalog tests: mapping, fingerprint, validation, grants, TTL, contracts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr, ValidationError

from inquest.code_intel.model import ForeignKeyRef
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import InvestigationsBase
from inquest.profiles.grants import GrantPort
from inquest.profiles.model import ProfileService, SubjectRef, TenantProfile
from inquest.runtime.config import RuntimeConfig
from inquest.runtime.db import (
    CatalogSnapshotPort,
    DatabaseCatalogPort,
    DatabaseCatalogRequest,
    DatabaseCatalogService,
    DatabaseDialect,
    DatasourceError,
    DatasourceRef,
    FailureStage,
    InMemoryCatalogStore,
    ReflectedColumn,
    ReflectedTable,
    StoredCatalog,
    TableOutcome,
    fingerprint_tables,
    map_db_error,
    reflect_to_tables,
    resolve_datasource_ref,
)
from inquest.runtime.persistence.stores import DbCatalogStore
from tests.doubles import (
    AllowAllGrants,
    DenyAllGrants,
    ScriptedCatalog,
    assert_catalog_port_contract,
)


def _columns(*specs: tuple[str, str, bool]) -> tuple[ReflectedColumn, ...]:
    return tuple(ReflectedColumn(name=n, data_type=t, nullable=nu) for n, t, nu in specs)


def _orders_table() -> ReflectedTable:
    return ReflectedTable(
        name="orders",
        columns=_columns(("id", "INTEGER", False), ("offer_id", "TEXT", True)),
        primary_key=("id",),
        foreign_keys=(
            ForeignKeyRef(columns=("offer_id",), ref_table="offers", ref_columns=("id",)),
        ),
    )


def _offers_table() -> ReflectedTable:
    return ReflectedTable(
        name="offers",
        columns=_columns(
            ("id", "INTEGER", False),
        ),
        primary_key=("id",),
        foreign_keys=(),
    )


def _source(**overrides: object) -> DatasourceRef:
    fields: dict[str, object] = {
        "datasource_id": "shop",
        "dialect": DatabaseDialect.POSTGRESQL,
        "dsn": SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    }
    fields.update(overrides)
    return DatasourceRef(**fields)  # type: ignore[arg-type]


def _request(**overrides: object) -> DatabaseCatalogRequest:
    fields: dict[str, object] = {"tenant_id": "t", "source": _source()}
    fields.update(overrides)
    return DatabaseCatalogRequest(**fields)  # type: ignore[arg-type]


def _service(
    grants: GrantPort | None = None,
    store: CatalogSnapshotPort | None = None,
    config: RuntimeConfig | None = None,
) -> DatabaseCatalogService:
    return DatabaseCatalogService(
        grants or AllowAllGrants(),
        store or InMemoryCatalogStore(),
        config or RuntimeConfig(),
    )


def _stub_reflect(*tables: ReflectedTable):  # type: ignore[no-untyped-def]
    async def _fake(
        source: DatasourceRef,
        table_allowlist: tuple[str, ...] | None = None,
        count_timeout_s: float | None = None,
        count_budget_s: float | None = None,
    ) -> list[ReflectedTable]:
        _ = (source, table_allowlist, count_timeout_s, count_budget_s)
        return list(tables)

    return _fake


def test_reflect_maps_shapes() -> None:
    """Reflected rows project onto shared TableSchema rows with datasource stamp."""
    (table,) = reflect_to_tables([_orders_table()], "shop")
    assert table.table_ref.table_name == "orders"
    assert table.table_ref.datasource_id == "shop"
    assert [c.name for c in table.columns] == ["id", "offer_id"]
    assert table.columns[1].data_type == "TEXT"
    assert table.columns[1].nullable is True
    assert table.primary_key == ("id",)
    assert table.foreign_keys[0].ref_table == "offers"


def test_fingerprint_stable_order_insensitive_but_shape_sensitive() -> None:
    """Reordering never rebuilds; any shape edit does."""
    assert fingerprint_tables([_orders_table(), _offers_table()]) == fingerprint_tables(
        [_offers_table(), _orders_table()]
    )
    changed = ReflectedTable(
        name="orders",
        columns=_columns(("id", "BIGINT", False), ("offer_id", "TEXT", True)),
        primary_key=("id",),
        foreign_keys=(),
    )
    assert fingerprint_tables([changed]) != fingerprint_tables([_orders_table()])
    assert fingerprint_tables([]) == fingerprint_tables([])


def test_request_validation() -> None:
    """Tenant identity is enforced at the boundary."""
    with pytest.raises(ValidationError):
        DatabaseCatalogRequest(tenant_id="", source=_source())  # type: ignore[arg-type]


def test_resolve_datasource_from_profile_and_secrets() -> None:
    """Dialect and schema ride the profile; the DSN rides the secrets chain."""
    profiles = ProfileService()
    profiles.put(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(
                SubjectRef(
                    datasource_id="shop",
                    system="catalog",
                    dialect="oracle",
                    namespace="SHOPSCHEMA",
                ),
            ),
            revision="r1",
        )
    )
    ref = resolve_datasource_ref(
        profiles,
        lambda r: SecretStr("oracle+oracledb://u:p@localhost:1521/svc") if r.key else None,
        "t",
        "checkout",
        "shop",
    )
    assert ref.dialect is DatabaseDialect.ORACLE
    assert ref.namespace == "SHOPSCHEMA"
    assert ref.dsn.get_secret_value().startswith("oracle+oracledb://")
    with pytest.raises(DatasourceError, match="unknown profile"):
        resolve_datasource_ref(profiles, lambda r: None, "t", "ghost", "shop")
    with pytest.raises(DatasourceError, match="not in scope"):
        resolve_datasource_ref(profiles, lambda r: None, "t", "checkout", "other")
    with pytest.raises(DatasourceError, match="missing DSN"):
        resolve_datasource_ref(profiles, lambda r: None, "t", "checkout", "shop")


def test_grant_refusal_records_and_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    """One refused table is recorded and skipped; the capture still succeeds."""
    service = _service(grants=DenyAllGrants())
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table()))
    result = asyncio.run(service.capture(_request()))
    assert [t.table_ref.table_name for t in result.tables] == []
    assert result.outcomes.get("orders") is TableOutcome.REFUSED
    (failure,) = result.failures
    assert failure.qualified_key == "orders"
    assert failure.stage is FailureStage.GRANT_ADMIT
    assert failure.outcome is TableOutcome.REFUSED


def test_allowlist_missing_names_warn_and_exclude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unknown allowlist entries are dropped, never queried; known tables flow."""
    service = _service()
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table()))
    result = asyncio.run(service.capture(_request(table_allowlist=("orders", "ghost"))))
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert result.truncated is False


def test_allowlist_qualified_name_selects_one_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """Qualified allowlists select one schema while bare names select all matches."""
    service = _service()
    monkeypatch.setattr(
        service,
        "_reflect",
        _stub_reflect(
            _orders_table().model_copy(update={"schema_name": "billing"}),
            _orders_table().model_copy(update={"schema_name": "archive"}),
        ),
    )
    qualified = asyncio.run(service.capture(_request(table_allowlist=("BILLING.orders",))))
    assert [
        (table.table_ref.schema_name, table.table_ref.table_name) for table in qualified.tables
    ] == [("billing", "orders")]
    bare = asyncio.run(service.capture(_request(table_allowlist=("orders",))))
    assert {table.table_ref.schema_name for table in bare.tables} == {"billing", "archive"}


def test_collect_pushes_allowlist_past_table_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allowlisted tables only: per-table inspection never touches the rest."""
    from unittest import mock

    import sqlalchemy as sa

    import inquest.runtime.db as db_module

    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE product (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE ghost (id INTEGER PRIMARY KEY)")

    recorders: list[mock.Mock] = []
    real_inspect = sa.inspect

    def _recording(sync_conn: object) -> mock.Mock:
        recorder = mock.Mock(wraps=real_inspect(sync_conn))  # type: ignore[arg-type]
        recorders.append(recorder)
        return recorder

    monkeypatch.setattr(db_module, "inspect", _recording)
    with engine.connect() as conn:
        tables = db_module._collect_postgres(conn, _source(), ("orders",))
    assert [table.name for table in tables] == ["orders"]
    per_table_calls = [
        call
        for recorder in recorders
        for method in ("get_columns", "get_pk_constraint", "get_foreign_keys")
        for call in getattr(recorder, method).call_args_list
    ]
    assert per_table_calls, "expected per-table inspector calls to observe"
    assert {call.args[0] for call in per_table_calls} == {"orders"}


def _stored_full(now: datetime) -> InMemoryCatalogStore:
    full = reflect_to_tables([_orders_table(), _offers_table()], "shop")
    return InMemoryCatalogStore(
        [
            StoredCatalog(
                tenant_id="t",
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                fingerprint=fingerprint_tables([_orders_table(), _offers_table()]),
                tables=full,
                reflected_at=now,
                checked_at=now,
            )
        ]
    )


async def _boom(
    source: DatasourceRef,
    table_allowlist: tuple[str, ...] | None = None,
    count_timeout_s: float | None = None,
    count_budget_s: float | None = None,
) -> list[ReflectedTable]:
    _ = (table_allowlist, count_timeout_s, count_budget_s)
    raise AssertionError("must not reflect a fresh snapshot")


def test_scoped_capture_serves_filtered_snapshot_without_reflect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh snapshot serves scoped requests filtered, never full, never reflected."""
    service = _service(store=_stored_full(datetime.now(UTC)))
    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(service.capture(_request(table_allowlist=("orders", "ghost"))))
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert result.from_snapshot is True


def test_scoped_capture_never_writes_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subset reflect must not overwrite the full-catalog snapshot row."""
    from datetime import timedelta

    now = datetime.now(UTC)
    store = _stored_full(now - timedelta(hours=1))
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table()))
    result = asyncio.run(service.capture(_request(table_allowlist=("orders",))))
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert result.from_snapshot is False
    stored = store.get("t", "shop")
    assert stored is not None
    assert [t.table_ref.table_name for t in stored.tables] == ["orders", "offers"]


def test_full_capture_serves_everything_without_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ceiling: every admitted table is served and persisted."""
    service = _service()
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_offers_table(), _orders_table()))
    result = asyncio.run(service.capture(_request()))
    assert [t.table_ref.table_name for t in result.tables] == ["offers", "orders"]
    assert result.truncated is False
    assert result.limitation_code == ""
    stored = service._snapshots.get("t", "shop")  # type: ignore[attr-defined]
    assert stored is not None
    assert [t.table_ref.table_name for t in stored.tables] == ["offers", "orders"]


def test_full_capture_merges_new_with_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new read refreshes what it saw; preserved rows keep last-good knowledge."""
    now = datetime.now(UTC)
    legacy = _orders_table().model_copy(update={"name": "legacy"})
    changed = _orders_table().model_copy(update={"columns": _columns(("id", "TEXT", False))})
    stored = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="deadbeef",
        tables=reflect_to_tables([_orders_table(), legacy], "shop"),
        counts={"legacy": 7},
        counts_at=now,
        outcomes={"legacy": TableOutcome.GUARDED},
        reflected_at=now,
        checked_at=now,
    )
    service = _service(store=InMemoryCatalogStore([stored]))
    monkeypatch.setattr(service, "_reflect", _stub_reflect(changed, _offers_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert [t.table_ref.table_name for t in result.tables] == [
        "orders",
        "legacy",
        "offers",
    ]
    (merged_orders,) = [t for t in result.tables if t.table_ref.table_name == "orders"]
    assert [c.data_type for c in merged_orders.columns] == ["TEXT"]
    assert result.counts.get("legacy") == 7
    assert result.outcomes.get("legacy") is TableOutcome.GUARDED
    assert result.truncated is False
    persisted = service._snapshots.get("t", "shop")  # type: ignore[attr-defined]
    assert persisted is not None
    assert [t.table_ref.table_name for t in persisted.tables] == [
        "orders",
        "legacy",
        "offers",
    ]


def test_full_capture_drops_live_refusals_from_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A live grant denial wins over stale snapshot rows for that key."""
    from inquest.profiles.grants import Grant, GrantService

    now = datetime.now(UTC)
    stored = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="deadbeef",
        tables=reflect_to_tables([_orders_table(), _offers_table()], "shop"),
        reflected_at=now,
        checked_at=now,
    )
    grants = GrantService()
    grants.issue(
        Grant(
            tenant_id="t",
            capability="db.read",
            datasource_id="shop",
            resource="orders",
        )
    )
    service = _service(grants=grants, store=InMemoryCatalogStore([stored]))
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table(), _offers_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert result.outcomes.get("offers") is TableOutcome.REFUSED
    assert [f.qualified_key for f in result.failures] == ["offers"]
    persisted = service._snapshots.get("t", "shop")  # type: ignore[attr-defined]
    assert persisted is not None
    assert [t.table_ref.table_name for t in persisted.tables] == ["orders"]


def test_reflected_schema_is_preserved_in_table_identity() -> None:
    """Same-named tables from different schemas remain distinguishable."""
    tables = reflect_to_tables(
        [
            _orders_table().model_copy(update={"schema_name": "sales"}),
            _orders_table().model_copy(update={"schema_name": "archive"}),
        ],
        "shop",
    )
    assert [table.table_ref.schema_name for table in tables] == ["sales", "archive"]


def test_fresh_snapshot_reused_without_reflect_or_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A young snapshot short-circuits: no reflection, no grant checks."""
    now = datetime.now(UTC)
    tables = reflect_to_tables([_orders_table()], "shop")
    stored = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint_tables([_orders_table()]),
        tables=tables,
        reflected_at=now,
        checked_at=now,
    )
    store = InMemoryCatalogStore([stored])
    grants = AllowAllGrants()
    service = _service(grants=grants, store=store)

    async def _boom(source: DatasourceRef) -> list[ReflectedTable]:
        raise AssertionError("must not reflect a fresh snapshot")

    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(service.capture(_request(max_age_s=3600.0)))
    assert result.from_snapshot is True
    assert [t.table_ref.table_name for t in result.tables] == ["orders"]
    assert grants.checked == []


def test_force_refresh_verifies_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same fingerprint on rescan touches checked_at and serves stored rows."""
    now = datetime.now(UTC)
    tables = reflect_to_tables([_orders_table()], "shop")
    stored = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint_tables([_orders_table()]),
        tables=tables,
        reflected_at=now,
        checked_at=now,
    )
    store = InMemoryCatalogStore([stored])
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert result.from_snapshot is True
    assert result.tables == tables
    assert store.get("t", "shop") is not None
    assert store.get("t", "shop").checked_at >= now  # type: ignore[union-attr]


def test_changed_fingerprint_rebuilds(monkeypatch: pytest.MonkeyPatch) -> None:
    """A changed catalog stores a new snapshot and serves it fresh."""
    now = datetime.now(UTC)
    stored = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="deadbeef",
        tables=(),
        reflected_at=now,
        checked_at=now,
    )
    store = InMemoryCatalogStore([stored])
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table(), _offers_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert result.from_snapshot is False
    assert [t.table_ref.table_name for t in result.tables] == ["orders", "offers"]
    assert store.get("t", "shop") is not None
    assert store.get("t", "shop").fingerprint != "deadbeef"  # type: ignore[union-attr]


def test_map_db_error_typing() -> None:
    """Provider failures map onto the typed taxonomy; unknown errors pass through."""

    class _SqlState(Exception):
        def __init__(self) -> None:
            super().__init__("denied")
            self.sqlstate = "28000"

    class _OracleCode(Exception):
        def __init__(self) -> None:
            super().__init__("bad logon")
            self.code = 1017

    class _MissingCatalog(Exception):
        def __init__(self) -> None:
            super().__init__("no such db")
            self.sqlstate = "3D000"

    from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError

    timeout_mapped = map_db_error(TimeoutError(), "shop")
    assert isinstance(timeout_mapped, ResiliencyError)
    assert timeout_mapped.kind is FailureKind.TIMEOUT
    assert isinstance(map_db_error(_SqlState(), "shop"), AuthFailedError)
    assert isinstance(map_db_error(_OracleCode(), "shop"), AuthFailedError)
    assert isinstance(map_db_error(_MissingCatalog(), "shop"), DatasourceError)
    down_mapped = map_db_error(ConnectionError("down"), "shop")
    assert isinstance(down_mapped, ResiliencyError)
    assert down_mapped.kind is FailureKind.UNAVAILABLE
    boom = ValueError("plain bug")
    assert map_db_error(boom, "shop") is boom


def test_contract_holds_for_fake() -> None:
    """Shared catalog contract passes against the scripted fake."""
    assert_catalog_port_contract(lambda: ScriptedCatalog())
    assert isinstance(ScriptedCatalog(), DatabaseCatalogPort)


def _sqlite_pool() -> EnginePool:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def _create() -> None:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    asyncio.run(_create())
    return pool


def _orders_counted() -> ReflectedTable:
    return _orders_table().model_copy(update={"row_count": 7, "outcome": TableOutcome.GUARDED})


def test_fresh_capture_with_counts_persists_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """include_counts stores counts/outcomes/missing with a counts_at stamp."""
    store = InMemoryCatalogStore()
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_counted(), _offers_table()))
    before = datetime.now(UTC)
    result = asyncio.run(service.capture(_request(include_counts=True)))
    assert result.from_snapshot is False
    assert result.counts == {"orders": 7}
    assert result.outcomes == {"orders": TableOutcome.GUARDED}
    assert result.missing_fk_targets == ()
    stored = store.get("t", "shop")
    assert stored is not None
    assert stored.counts == {"orders": 7}
    assert stored.counts_at is not None and stored.counts_at >= before
    assert stored.outcomes == {"orders": TableOutcome.GUARDED}
    assert stored.missing_fk_targets == ()


def _stored_with_signals(now: datetime) -> StoredCatalog:
    return StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint_tables([_orders_table(), _offers_table()]),
        tables=reflect_to_tables([_orders_table(), _offers_table()], "shop"),
        counts={"orders": 7},
        counts_at=now,
        outcomes={"orders": TableOutcome.GUARDED},
        missing_fk_targets=("ghost.ref",),
        reflected_at=now,
        checked_at=now,
    )


def test_reuse_path_serves_stored_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """A young snapshot serves its persisted count signals without reflecting."""
    now = datetime.now(UTC)
    service = _service(store=InMemoryCatalogStore([_stored_with_signals(now)]))
    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(service.capture(_request(max_age_s=3600.0)))
    assert result.from_snapshot is True
    assert result.counts == {"orders": 7}
    assert result.outcomes == {"orders": TableOutcome.GUARDED}
    assert result.missing_fk_targets == ("ghost.ref",)


def test_structure_only_refresh_preserves_last_good_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rescan without counts keeps last-good counts; outcomes stay fresh."""
    now = datetime.now(UTC)
    stale = _stored_with_signals(now).model_copy(update={"fingerprint": "stale-fp"})
    store = InMemoryCatalogStore([stale])
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table(), _offers_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert result.from_snapshot is False
    assert result.counts == {"orders": 7}
    assert result.outcomes == {}
    stored = store.get("t", "shop")
    assert stored is not None
    assert stored.counts == {"orders": 7}
    assert stored.counts_at == now
    assert stored.outcomes == {}


def test_unchanged_fingerprint_folds_fresh_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same fingerprint serves stored counts but folds fresh outcomes.

    A structurally-unchanged rescan whose live read is clean clears the
    stale guard from both the served result and the persisted snapshot
    instead of serving it stale forever.
    """
    now = datetime.now(UTC)
    store = InMemoryCatalogStore([_stored_with_signals(now)])
    service = _service(store=store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table(), _offers_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert result.from_snapshot is True
    assert result.counts == {"orders": 7}
    assert result.outcomes == {}
    assert result.missing_fk_targets == ()
    assert result.failures == ()
    stored = store.get("t", "shop")
    assert stored is not None
    assert stored.counts == {"orders": 7}
    assert stored.outcomes == {}
    assert stored.missing_fk_targets == ()


def test_store_round_trip_with_count_signals_sqlite() -> None:
    """Snapshot put/get round-trips counts, outcomes, missing, and counts_at."""
    pool = _sqlite_pool()
    try:
        store = DbCatalogStore(pool)
        now = datetime.now(UTC)
        snapshot = _stored_with_signals(now)
        assert store.get("t", "shop") is None
        store.put(snapshot)
        found = store.get("t", "shop")
        assert found is not None
        assert found.counts == {"orders": 7}
        assert found.counts_at == now
        assert found.outcomes == {"orders": TableOutcome.GUARDED}
        assert found.missing_fk_targets == ("ghost.ref",)
    finally:
        asyncio.run(pool.dispose())


def test_migration_offline_adds_count_signals(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Migration 0013 adds the count-signal columns with a matching downgrade."""
    cfg = _chain_config(monkeypatch)
    command.upgrade(cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out.upper()
    assert "ADD COLUMN COUNTS JSON" in upgrade_sql
    assert "ADD COLUMN COUNTS_AT" in upgrade_sql
    assert "ADD COLUMN OUTCOMES JSON" in upgrade_sql
    assert "ADD COLUMN MISSING_FK_TARGETS JSON" in upgrade_sql
    command.downgrade(cfg, "head:base", sql=True)
    downgrade_sql = capsys.readouterr().out.upper()
    assert "DROP COLUMN MISSING_FK_TARGETS" in downgrade_sql
    assert "DROP COLUMN COUNTS" in downgrade_sql


def test_store_round_trip_sqlite() -> None:
    """Snapshot put/get/touch round-trips through the investigations chain."""

    pool = _sqlite_pool()
    store = DbCatalogStore(pool)
    now = datetime.now(UTC)
    snapshot = StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint_tables([_orders_table()]),
        tables=reflect_to_tables([_orders_table()], "shop"),
        reflected_at=now,
        checked_at=now,
    )
    assert store.get("t", "shop") is None
    store.put(snapshot)
    found = store.get("t", "shop")
    assert found is not None
    assert found.fingerprint == snapshot.fingerprint
    assert [t.table_ref.table_name for t in found.tables] == ["orders"]
    later = datetime.now(UTC)
    store.touch("t", "shop", later)
    assert store.get("t", "shop") is not None
    asyncio.run(pool.dispose())


def test_subject_ref_carries_datasource_info() -> None:
    """Profile subjects pin dialect and namespace for catalog resolution."""
    subject = SubjectRef(datasource_id="shop", system="catalog")
    assert subject.dialect == "postgresql"
    assert subject.namespace is None
    pinned = SubjectRef(
        datasource_id="shop", system="catalog", dialect="oracle", namespace="SHOPSCHEMA"
    )
    assert pinned.namespace == "SHOPSCHEMA"
    assert (
        TenantProfile(tenant_id="t", name="n", subjects=(pinned,), revision="r").subjects[0].dialect
        == "oracle"
    )


def _chain_config(monkeypatch: pytest.MonkeyPatch) -> Config:
    """Point Alembic at the investigations chain with a connectionless Postgres URL."""
    root = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "inquest"
        / "foundation"
        / "persistence"
        / "migrations"
        / "investigations"
    )
    monkeypatch.setenv("INQUEST_PERSISTENCE_METADATA_DSN", "postgresql://")
    monkeypatch.setenv("INQUEST_PERSISTENCE_INVESTIGATIONS_DSN", "postgresql://")
    cfg = Config()
    cfg.set_main_option("script_location", str(root))
    return cfg


def test_migration_offline_renders_catalog_table(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Upgrade SQL creates the snapshot table then renames it to catalog.

    Migration 0002 is frozen history: it creates DATASOURCE_UNIVERSE_SNAPSHOT,
    and 0004 renames table, constraints, and policy to catalog names.
    """

    cfg = _chain_config(monkeypatch)
    command.upgrade(cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out.upper()
    assert "CREATE TABLE DATASOURCE_UNIVERSE_SNAPSHOT" in upgrade_sql
    assert "RENAME TO DATASOURCE_CATALOG_SNAPSHOT" in upgrade_sql
    assert "RENAME CONSTRAINT UQ_UNIVERSE_TENANT_SOURCE TO UQ_CATALOG_TENANT_SOURCE" in (
        upgrade_sql
    )
    assert "DATASOURCE_CATALOG_SNAPSHOT_TENANT_ISOLATION" in upgrade_sql
    command.downgrade(cfg, "head:base", sql=True)
    downgrade_sql = capsys.readouterr().out.upper()
    assert "RENAME TO DATASOURCE_UNIVERSE_SNAPSHOT" in downgrade_sql
    assert "DROP TABLE DATASOURCE_UNIVERSE_SNAPSHOT" in downgrade_sql
