"""C06 stats tests: sample persistence, janitor deletes, dual-write atomicity."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import InvestigationsBase
from inquest.runtime.db import (
    DatabaseDialect,
    StoredCatalog,
    TableSample,
    TableWindowFold,
)
from inquest.runtime.persistence.models import DatasourceTableStatRow
from inquest.runtime.persistence.stores import DbCatalogStore, DbTableStatsStore


def _pool() -> EnginePool:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def _create() -> None:
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    asyncio.run(_create())
    return pool


def _snapshot(**overrides: object) -> StoredCatalog:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": DatabaseDialect.POSTGRESQL,
        "fingerprint": "fp",
        "tables": (),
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


def _sample(**overrides: object) -> TableSample:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "schema_name": "billing",
        "table_name": "orders",
        "taken_at": datetime.now(UTC),
        "row_count": 7,
        "source": "count",
        "duration_ms": None,
    }
    fields.update(overrides)
    return TableSample(**fields)  # type: ignore[arg-type]


async def _count_samples(pool: EnginePool, tenant_id: str) -> int:
    async with pool.session(DatabaseName.INVESTIGATIONS) as session:
        result = await session.execute(
            select(func.count())
            .select_from(DatasourceTableStatRow)
            .where(DatasourceTableStatRow.tenant_id == tenant_id)
        )
        return int(result.scalar() or 0)


def test_dual_write_persists_samples_with_folded_windows() -> None:
    """One commit lands the sample row and the folded snapshot windows."""
    pool = _pool()
    try:
        store = DbCatalogStore(pool)
        now = datetime.now(UTC)
        snapshot = _snapshot(
            counts={"billing.orders": 7},
            counts_at=now,
            windows={"billing.orders": TableWindowFold(last_count=7, last_ts=now)},
        )
        stored = asyncio.run(store.aput_with_samples(snapshot, [_sample(taken_at=now)]))
        assert stored.counts == {"billing.orders": 7}
        assert stored.windows["billing.orders"].last_count == 7
        assert asyncio.run(_count_samples(pool, "t")) == 1
        found = asyncio.run(store.aget("t", "shop"))
        assert found is not None
        assert found.windows["billing.orders"].v_1h is None
        assert found.trend_outcomes == {}
    finally:
        asyncio.run(pool.dispose())


def test_trend_outcomes_round_trip_with_windows_sqlite() -> None:
    """Poller-owned trends persist beside capture-owned outcomes, writer-separated."""
    from inquest.runtime.db import TableOutcome

    pool = _pool()
    try:
        store = DbCatalogStore(pool)
        now = datetime.now(UTC)
        snapshot = _snapshot(
            outcomes={"billing.orders": TableOutcome.TIMEOUT},
            trend_outcomes={"billing.orders": TableOutcome.CHURN},
            windows={"billing.orders": TableWindowFold(last_count=7, last_ts=now)},
        )
        asyncio.run(store.aput_with_samples(snapshot, [_sample(taken_at=now)]))
        found = asyncio.run(store.aget("t", "shop"))
        assert found is not None
        assert found.outcomes == {"billing.orders": TableOutcome.TIMEOUT}
        assert found.trend_outcomes == {"billing.orders": TableOutcome.CHURN}
    finally:
        asyncio.run(pool.dispose())


def test_dual_write_is_atomic_when_the_snapshot_write_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing snapshot put rolls back the staged samples: both or neither."""
    import inquest.runtime.persistence.stores as stores

    async def _boom(self: object, snapshot: StoredCatalog) -> StoredCatalog:
        _ = (self, snapshot)
        raise RuntimeError("snapshot write refused")

    pool = _pool()
    try:
        store = DbCatalogStore(pool)
        monkeypatch.setattr(stores.CatalogSnapshotRepository, "put", _boom)
        with pytest.raises(RuntimeError, match="snapshot write refused"):
            asyncio.run(store.aput_with_samples(_snapshot(), [_sample()]))
        assert asyncio.run(_count_samples(pool, "t")) == 0
    finally:
        asyncio.run(pool.dispose())


def test_janitor_deletes_only_expired_rows_of_one_tenant() -> None:
    """Retention deletes old samples for the calling tenant and keeps the rest."""
    pool = _pool()
    try:
        store = DbCatalogStore(pool)
        stats = DbTableStatsStore(pool)
        now = datetime.now(UTC)
        old = now - timedelta(days=100)
        asyncio.run(
            store.aput_with_samples(
                _snapshot(),
                [
                    _sample(taken_at=old),
                    _sample(taken_at=now),
                    _sample(tenant_id="other", taken_at=old),
                ],
            )
        )
        removed = asyncio.run(stats.delete_older_than("t", now - timedelta(days=90)))
        assert removed == 1
        assert asyncio.run(_count_samples(pool, "t")) == 1
        assert asyncio.run(_count_samples(pool, "other")) == 1
    finally:
        asyncio.run(pool.dispose())
