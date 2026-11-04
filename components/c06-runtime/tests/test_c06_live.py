"""Live cluster probe. Skipped unless INQUEST_TEST_ELASTIC_DSN is set."""

from __future__ import annotations

import os

import pytest

from inquest.runtime import (
    LogSearchRequest,
    RuntimeConfig,
    build_caller,
    build_elastic_log_search_service,
    reset_pool,
)
from inquest.runtime.pool import ElasticPool


@pytest.mark.skipif(
    not os.environ.get("INQUEST_TEST_ELASTIC_DSN"),
    reason="live elastic test needs INQUEST_TEST_ELASTIC_DSN",
)
def test_live_search_returns_typed_result() -> None:
    """Borrow a real client, run one scoped search, close the pool."""
    import asyncio

    dsn = os.environ["INQUEST_TEST_ELASTIC_DSN"]
    config = RuntimeConfig(hosts=dsn)
    pool = ElasticPool(config)
    client = pool.client("live-probe")

    async def _run() -> None:
        info = await client.info()
        assert info.meta.status == 200
        service = build_elastic_log_search_service(config, build_caller(client, 5.0))
        result = await service.search(LogSearchRequest(tenant_id="t", index="app"))
        assert result.total >= 0
        assert isinstance(result.hits, list)

    try:
        asyncio.run(_run())
    finally:
        asyncio.run(pool.close_all())
        reset_pool()
