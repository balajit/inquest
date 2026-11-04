"""Live probe checks. Skipped unless the per-system DSN is set."""

from __future__ import annotations

import os

import pytest
from pydantic import SecretStr


@pytest.mark.skipif(
    not os.environ.get("INQUEST_TEST_POSTGRES_DSN"),
    reason="live postgres test needs INQUEST_TEST_POSTGRES_DSN",
)
def test_postgres_probe_live() -> None:
    """SELECT 1 against a real Postgres answers PASS with latency."""
    import asyncio

    from inquest.profiles.probes import ProbeStatus
    from inquest.runtime import (
        DatabaseDialect,
        DatasourceRef,
        run_database_probe,
    )

    dsn = os.environ["INQUEST_TEST_POSTGRES_DSN"]
    source = DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr(dsn),
    )
    result = asyncio.run(run_database_probe("shop-db", source, 10.0))
    assert result.status is ProbeStatus.PASS
    assert result.latency_ms is not None and result.latency_ms >= 0


@pytest.mark.skipif(
    not os.environ.get("INQUEST_TEST_ELASTIC_DSN"),
    reason="live elastic test needs INQUEST_TEST_ELASTIC_DSN",
)
def test_search_probe_live() -> None:
    """Info ping against a real cluster answers PASS with latency."""
    import asyncio

    from elasticsearch import AsyncElasticsearch

    from inquest.profiles.probes import ProbeStatus
    from inquest.runtime import run_search_probe

    dsn = os.environ["INQUEST_TEST_ELASTIC_DSN"]
    client = AsyncElasticsearch(dsn, request_timeout=10)

    async def _run() -> None:
        result = await run_search_probe("logs", client, 10.0)
        assert result.status is ProbeStatus.PASS
        assert result.latency_ms is not None and result.latency_ms >= 0

    try:
        asyncio.run(_run())
    finally:
        asyncio.run(client.close())
