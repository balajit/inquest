"""Datasource erasure: one transaction drops snapshot, signals, and samples."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.runtime.db import StoredCatalog, TableSample
from inquest.runtime.persistence.repositories import TableStatsRepository
from inquest.runtime.persistence.stores import (
    DbCatalogStore,
    DbDatasourceErasure,
    DbSignalsStore,
    DbTableStatsStore,
)


def _snapshot(**overrides: object) -> StoredCatalog:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": "oracle",
        "fingerprint": "fp",
        "tables": (),
        "counts": {},
        "counts_at": None,
        "outcomes": {},
        "trend_outcomes": {},
        "missing_fk_targets": (),
        "windows": {},
        "reflected_at": now,
        "checked_at": now,
    }
    fields.update(overrides)
    return StoredCatalog(**fields)  # type: ignore[arg-type]


def test_erase_removes_snapshot_signals_and_samples() -> None:
    """One commit drops all three read-models; absent rows count zero."""

    async def scenario() -> None:
        pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)
        try:
            now = datetime.now(UTC)
            await DbCatalogStore(pool).aput(_snapshot())
            await DbSignalsStore(pool).amark_verified("t", "shop", True, now)
            store = DbTableStatsStore(pool)
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                await TableStatsRepository(session).put_samples(
                    [
                        TableSample(
                            tenant_id="t",
                            datasource_id="shop",
                            schema_name="billing",
                            table_name="orders",
                            taken_at=now,
                            row_count=9,
                            source="count",
                            duration_ms=None,
                        )
                    ]
                )
                await session.commit()
            removed = await DbDatasourceErasure(pool).aerase("t", "shop")
            assert removed == {"snapshot": 1, "signals": 1, "samples": 1}
            assert await DbCatalogStore(pool).aget("t", "shop") is None
            assert await DbSignalsStore(pool).aget("t", "shop") == (False, None)
            assert await store.delete_older_than("t", datetime.now(UTC)) == 0
            again = await DbDatasourceErasure(pool).aerase("t", "shop")
            assert again == {"snapshot": 0, "signals": 0, "samples": 0}
        finally:
            await pool.dispose()

    asyncio.run(scenario())
