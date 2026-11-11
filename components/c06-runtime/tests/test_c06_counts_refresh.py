"""C06 inline refresh tests: D8 staleness net on snapshot reads."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from inquest.runtime.config import RuntimeConfig
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseCatalogService,
    DatabaseDialect,
    DatasourceError,
    DatasourceRef,
    InMemoryCatalogStore,
    ReflectedColumn,
    ReflectedTable,
    StoredCatalog,
    TableOutcome,
    TableWindowFold,
    fingerprint_tables,
    parse_duration_s,
    reflect_to_tables,
)
from tests.doubles import AllowAllGrants


def _columns(*specs: tuple[str, int | str, bool]) -> tuple[ReflectedColumn, ...]:
    return tuple(ReflectedColumn(name=n, data_type=str(t), nullable=nu) for n, t, nu in specs)


def _orders_table() -> ReflectedTable:
    return ReflectedTable(
        name="orders",
        schema_name="billing",
        columns=_columns(("id", "INTEGER", False)),
        primary_key=("id",),
        foreign_keys=(),
    )


def _source(**overrides: object) -> DatasourceRef:
    fields: dict[str, object] = {
        "datasource_id": "shop",
        "dialect": DatabaseDialect.ORACLE,
        "dsn": SecretStr("oracle+oracledb://u:p@db.internal/svc"),
    }
    fields.update(overrides)
    return DatasourceRef(**fields)  # type: ignore[arg-type]


def _request(**overrides: object) -> DatabaseCatalogRequest:
    fields: dict[str, object] = {"tenant_id": "t", "source": _source()}
    fields.update(overrides)
    return DatabaseCatalogRequest(**fields)  # type: ignore[arg-type]


def _service(store: InMemoryCatalogStore | None = None) -> DatabaseCatalogService:
    return DatabaseCatalogService(
        AllowAllGrants(), store or InMemoryCatalogStore(), RuntimeConfig()
    )


def _stored(now: datetime, **overrides: object) -> StoredCatalog:
    tables = reflect_to_tables([_orders_table()], "shop")
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": DatabaseDialect.ORACLE,
        "fingerprint": fingerprint_tables([_orders_table()]),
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


def _boom(source: object, *args: object, **kwargs: object) -> object:
    raise AssertionError("reflection must not run")


def test_parse_duration_accepts_units_and_rejects_garbage() -> None:
    """Durations parse per suffix; garbage fails closed with DatasourceError."""
    assert parse_duration_s("24h") == 86400.0
    assert parse_duration_s("90d") == 90 * 86400.0
    assert parse_duration_s("30m") == 1800.0
    assert parse_duration_s("10s") == 10.0
    for bad in ("", "24", "24x", "0h", "-5m", "ms", "hour"):
        with pytest.raises(DatasourceError):
            parse_duration_s(bad)


def test_stale_snapshot_read_refreshes_counts_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A snapshot read with old counts folds a bounded pass and rewrites the row."""
    now = datetime.now(UTC)
    old = now - timedelta(hours=25)
    store = InMemoryCatalogStore([_stored(now, counts={"billing.orders": 5}, counts_at=old)])
    service = _service(store)
    counted = _orders_table().model_copy(update={"row_count": 9})
    monkeypatch.setattr(service, "_reflect", _stub_reflect(counted))
    result = asyncio.run(service.capture(_request()))
    assert result.from_snapshot is True
    assert result.counts == {"billing.orders": 9}
    assert result.counts_at is not None and result.counts_at >= now
    assert result.outcomes == {}
    stored = store.get("t", "shop")
    assert stored is not None
    assert stored.counts == {"billing.orders": 9}
    assert stored.counts_at == result.counts_at
    assert stored.windows["billing.orders"].last_count == 9
    # Structure never moves on a count refresh.
    assert stored.fingerprint == fingerprint_tables([_orders_table()])
    assert stored.reflected_at == now


def test_unchanged_rescan_refreshes_stale_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fingerprint-unchanged path refreshes stale counts before serving."""
    now = datetime.now(UTC)
    old = now - timedelta(hours=25)
    store = InMemoryCatalogStore([_stored(old, counts={"billing.orders": 5}, counts_at=old)])
    service = _service(store)
    counted = _orders_table().model_copy(update={"row_count": 11})
    monkeypatch.setattr(service, "_reflect", _stub_reflect(counted))
    result = asyncio.run(service.capture(_request()))
    assert result.from_snapshot is True
    assert result.counts == {"billing.orders": 11}
    assert result.counts_at is not None and result.counts_at >= now


def test_fresh_counts_skip_the_inline_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fresh counts serve without reflecting, even when counts were requested."""
    now = datetime.now(UTC)
    store = InMemoryCatalogStore([_stored(now, counts={"billing.orders": 5}, counts_at=now)])
    service = _service(store)
    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(service.capture(_request(include_counts=True)))
    assert result.from_snapshot is True
    assert result.counts == {"billing.orders": 5}
    assert result.counts_at == now


def test_absent_counts_refresh_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No prior counts and no request means no refresh; asking takes them."""
    now = datetime.now(UTC)
    store = InMemoryCatalogStore([_stored(now)])
    service = _service(store)
    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(service.capture(_request()))
    assert result.counts == {}
    assert result.counts_at is None

    counted = _orders_table().model_copy(update={"row_count": 3})
    monkeypatch.setattr(service, "_reflect", _stub_reflect(counted))
    asked = asyncio.run(service.capture(_request(include_counts=True)))
    assert asked.counts == {"billing.orders": 3}
    assert asked.counts_at is not None


def test_inline_refresh_failure_serves_last_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed bounded pass degrades to stale signals, never a failed read."""

    async def _fail(
        source: DatasourceRef,
        table_allowlist: tuple[str, ...] | None = None,
        count_timeout_s: float | None = None,
        count_budget_s: float | None = None,
    ) -> list[ReflectedTable]:
        raise TimeoutError("oracle gone")

    now = datetime.now(UTC)
    old = now - timedelta(hours=25)
    store = InMemoryCatalogStore([_stored(now, counts={"billing.orders": 5}, counts_at=old)])
    service = _service(store)
    monkeypatch.setattr(service, "_reflect", _fail)
    result = asyncio.run(service.capture(_request()))
    assert result.from_snapshot is True
    assert result.counts == {"billing.orders": 5}
    assert result.counts_at == old


def test_postgres_snapshot_never_refreshes_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dialects without a count primitive skip the inline net entirely."""
    now = datetime.now(UTC)
    old = now - timedelta(hours=25)
    stored = _stored(now, dialect=DatabaseDialect.POSTGRESQL)
    stored = stored.model_copy(update={"counts": {"orders": 5}, "counts_at": old})
    store = InMemoryCatalogStore([stored])
    service = _service(store)
    monkeypatch.setattr(service, "_reflect", _boom)
    result = asyncio.run(
        service.capture(_request(source=_source(dialect=DatabaseDialect.POSTGRESQL)))
    )
    assert result.from_snapshot is True
    assert result.counts == {"orders": 5}
    assert result.counts_at == old


def test_rebuild_preserves_poller_owned_trends(monkeypatch: pytest.MonkeyPatch) -> None:
    """A structural rebuild carries trend outcomes; capture never clears them."""
    now = datetime.now(UTC)
    store = InMemoryCatalogStore(
        [
            _stored(
                now,
                trend_outcomes={"billing.orders": TableOutcome.CHURN},
            )
        ]
    )
    service = _service(store)
    evolved = ReflectedTable(
        name="orders",
        schema_name="billing",
        columns=_columns(("id", "INTEGER", False), ("note", "TEXT", True)),
        primary_key=("id",),
        foreign_keys=(),
        row_count=9,
    )
    monkeypatch.setattr(service, "_reflect", _stub_reflect(evolved))
    result = asyncio.run(service.capture(_request(force_refresh=True, include_counts=True)))
    assert result.from_snapshot is False
    assert result.trend_outcomes == {"billing.orders": TableOutcome.CHURN}
    stored = store.get("t", "shop")
    assert stored is not None
    assert stored.trend_outcomes == {"billing.orders": TableOutcome.CHURN}
    assert stored.counts == {"billing.orders": 9}


def test_rebuild_preserves_signals_for_missing_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rebuild merges: missing tables keep last-good rows and signals."""
    now = datetime.now(UTC)
    old = now - timedelta(hours=25)
    ghost = ReflectedTable(
        name="ghost", schema_name="billing", columns=_columns(("id", "INTEGER", True))
    )
    live = [_orders_table(), ghost]
    store = InMemoryCatalogStore(
        [
            _stored(
                now,
                tables=reflect_to_tables(live, "shop"),
                fingerprint=fingerprint_tables(live),
                counts={"billing.orders": 5, "billing.ghost": 9},
                counts_at=old,
                trend_outcomes={"billing.ghost": TableOutcome.CHURN},
                windows={
                    "billing.orders": TableWindowFold(last_count=5, last_ts=old),
                    "billing.ghost": TableWindowFold(last_count=9, last_ts=old),
                },
            )
        ]
    )
    service = _service(store)
    monkeypatch.setattr(service, "_reflect", _stub_reflect(_orders_table()))
    result = asyncio.run(service.capture(_request(force_refresh=True)))
    assert result.from_snapshot is False
    assert [t.table_ref.table_name for t in result.tables] == ["orders", "ghost"]
    assert result.counts == {"billing.orders": 5, "billing.ghost": 9}
    assert result.counts_at == old
    assert result.trend_outcomes == {"billing.ghost": TableOutcome.CHURN}
    stored = store.get("t", "shop")
    assert stored is not None
    assert [t.table_ref.table_name for t in stored.tables] == ["orders", "ghost"]
    assert stored.counts == {"billing.orders": 5, "billing.ghost": 9}
    assert set(stored.windows) == {"billing.orders", "billing.ghost"}
    assert stored.windows["billing.orders"].last_count == 5
    assert stored.trend_outcomes == {"billing.ghost": TableOutcome.CHURN}
