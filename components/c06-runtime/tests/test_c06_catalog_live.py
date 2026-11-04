"""Live datasource probes. Skipped unless the per-dialect DSN is set."""

from __future__ import annotations

import os

import pytest
from pydantic import SecretStr
from sqlalchemy import Column, Integer, MetaData, String, Table

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import InvestigationsBase
from inquest.runtime import (
    DatabaseCatalogRequest,
    DatabaseDialect,
    DatasourceRef,
    RuntimeConfig,
    build_database_catalog_service,
    build_db_database_catalog_service,
)
from tests.doubles import AllowAllGrants


@pytest.mark.skipif(
    not os.environ.get("INQUEST_TEST_POSTGRES_DSN"),
    reason="live postgres test needs INQUEST_TEST_POSTGRES_DSN",
)
def test_postgres_catalog_live() -> None:
    """Reflect a real Postgres table, persist the snapshot, verify reuse."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    dsn = os.environ["INQUEST_TEST_POSTGRES_DSN"]
    probe_table = Table(
        "inquest_probe_catalog",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("offer_id", String(64)),
    )
    engine = create_async_engine(dsn)

    async def _run() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(probe_table.create, checkfirst=True)
        try:
            pool = EnginePool(
                metadata_dsn="sqlite+aiosqlite:///:memory:",
                investigations_dsn="sqlite+aiosqlite:///:memory:",
            )
            async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
                await conn.run_sync(InvestigationsBase.metadata.create_all)
            service = build_db_database_catalog_service(pool, AllowAllGrants())
            request = DatabaseCatalogRequest(
                tenant_id="live-t",
                source=DatasourceRef(
                    datasource_id="shop",
                    dialect=DatabaseDialect.POSTGRESQL,
                    dsn=SecretStr(dsn),
                ),
                table_allowlist=("inquest_probe_catalog",),
                force_refresh=True,
            )
            fresh = await service.capture(request)
            assert fresh.from_snapshot is False
            assert [t.table_ref.table_name for t in fresh.tables] == ["inquest_probe_catalog"]
            assert {c.name for t in fresh.tables for c in t.columns} >= {"id", "offer_id"}
            reused = await service.capture(
                DatabaseCatalogRequest(
                    tenant_id="live-t",
                    source=DatasourceRef(
                        datasource_id="shop",
                        dialect=DatabaseDialect.POSTGRESQL,
                        dsn=SecretStr(dsn),
                    ),
                    table_allowlist=("inquest_probe_catalog",),
                    max_age_s=3600.0,
                )
            )
            assert reused.from_snapshot is True
            await pool.dispose()
        finally:
            async with engine.begin() as conn:
                await conn.run_sync(probe_table.drop, checkfirst=True)
            await engine.dispose()

    asyncio.run(_run())


@pytest.mark.skipif(
    not os.environ.get("INQUEST_TEST_ORACLE_DSN"),
    reason="live oracle test needs INQUEST_TEST_ORACLE_DSN",
)
def test_oracle_catalog_live() -> None:
    """Reflect a real Oracle catalog. Documents the sync-bridge path live."""
    import asyncio

    dsn = os.environ["INQUEST_TEST_ORACLE_DSN"]
    from inquest.runtime.db import InMemoryCatalogStore

    service = build_database_catalog_service(
        AllowAllGrants(), InMemoryCatalogStore(), RuntimeConfig()
    )
    request = DatabaseCatalogRequest(
        tenant_id="live-t",
        source=DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.ORACLE,
            dsn=SecretStr(dsn),
        ),
        force_refresh=True,
    )
    result = asyncio.run(service.capture(request))
    assert result.dialect is DatabaseDialect.ORACLE
    assert isinstance(result.tables, tuple)
