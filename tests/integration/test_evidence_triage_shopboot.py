"""Integration: triage join against the bootable situational Spring Boot app.

The app manufactures the failure live: /orders is healthy, /orders-buggy
queries the misspelled `orderss` table and the Postgres error is shipped to
the boot ES. One tenant pull must join code + live catalog + logs on the bad
name while both catalogs deny it, and the other tenant's identical error
stays invisible.
"""

from __future__ import annotations

import time

import httpx
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.edge.app import EdgeServices, create_app
from inquest.edge.enforcement import SessionState
from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
from inquest.evidence.model import EvidenceSource
from inquest.runtime.checkout import read_checkout
from inquest.runtime.db import DatabaseDialect, DatasourceRef
from inquest.runtime.elastic import build_caller
from inquest.runtime.persistence.stores import DbCatalogStore
from inquest.runtime.services import (
    build_database_catalog_service,
    build_elastic_log_search_service,
)
from tests.doubles import AllowAllGrants
from tests.integration.conftest import TENANT, running_server

TYPO = "orderss"


def _wait_es_doc(es_url: str, index: str, term: str, timeout_s: float = 60.0) -> None:
    import asyncio

    from elasticsearch import AsyncElasticsearch

    async def _poll() -> None:
        client = AsyncElasticsearch(es_url, request_timeout=10, retry_on_timeout=True)
        try:
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                try:
                    response = await client.search(
                        index=f"logs-t-{index}",
                        body={"query": {"match": {"message": term}}},
                    )
                except Exception:
                    await asyncio.sleep(2.0)
                    continue
                total = response.body["hits"]["total"]
                count = total["value"] if isinstance(total, dict) else total
                if count and int(count) >= 1:
                    return
                await asyncio.sleep(2.0)
            raise RuntimeError(f"error doc never shipped: {term}")
        finally:
            await client.close()

    asyncio.run(_poll())


def test_evidence_triage_shopboot(shopboot_stack, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Buggy read fails live; the pull joins code + logs and catalogs deny."""
    import asyncio

    from elasticsearch import AsyncElasticsearch

    from inquest.runtime import RuntimeConfig

    pg_dsn = str(shopboot_stack["pg_dsn"])
    es_url = str(shopboot_stack["es_url"])
    app_base = str(shopboot_stack["app_base"])
    checkout_dir = shopboot_stack["checkout_dir"]
    assert isinstance(checkout_dir, object)

    healthy = httpx.get(f"{app_base}/orders", timeout=30.0)
    assert healthy.status_code == 200, healthy.text
    assert "offer_id" in healthy.text

    buggy_t = httpx.get(f"{app_base}/orders-buggy", headers={"X-Tenant": TENANT}, timeout=30.0)
    assert buggy_t.status_code == 500, buggy_t.text
    buggy_other = httpx.get(f"{app_base}/orders-buggy", headers={"X-Tenant": "other"}, timeout=30.0)
    assert buggy_other.status_code == 500
    _wait_es_doc(es_url, str(shopboot_stack["es_index_base"]), TYPO)

    from pathlib import Path

    corpus = read_checkout(Path(str(checkout_dir)))
    client = AsyncElasticsearch(es_url, request_timeout=10)
    try:
        log_search = build_elastic_log_search_service(
            RuntimeConfig(hosts=es_url), build_caller(client, 5.0)
        )
        catalog = build_database_catalog_service(AllowAllGrants(), DbCatalogStore(snapshot_pool))
        providers = GatewayProviders(
            grants=AllowAllGrants(),
            code_search=CodeSearchService(),
            code_facts=CodeFactsService(),
            code_tables=CodeTableLinkService(),
            log_search=log_search,
            catalog=catalog,
            corpus=corpus,
            scope=RevisionScope(repo_ref="shopboot", revision="worktree"),
            table_datasource_id="shop",
            log_index=str(shopboot_stack["es_index_base"]),
            catalog_sources=(
                DatasourceRef(
                    datasource_id="shop",
                    dialect=DatabaseDialect.POSTGRESQL,
                    dsn=SecretStr(pg_dsn),
                ),
            ),
            catalog_table_allowlist=("product", "orders"),
        )
        app = create_app(
            EdgeServices(
                code_search=CodeSearchService(),
                log_search=log_search,
                catalog=catalog,
                evidence=FannedOutEvidenceGateway(providers),
                checkout_root=Path(str(checkout_dir)),
            ),
            enforce_auth=False,
            test_session=SessionState(user_id="integration-test", tenant_id=TENANT, is_root=True),
        )
        with running_server(app) as url:
            typo_pull = httpx.post(
                f"{url}/v1/evidence/retrieve",
                json={"tenant_id": TENANT, "query": TYPO, "limit": 50},
                timeout=120.0,
            )
            assert typo_pull.status_code == 200, typo_pull.text
            agree_pull = httpx.post(
                f"{url}/v1/evidence/retrieve",
                json={"tenant_id": TENANT, "query": "offer", "limit": 50},
                timeout=120.0,
            )
            assert agree_pull.status_code == 200, agree_pull.text
        typo = typo_pull.json()
        typo_sources = {row["source"] for row in typo["entries"]}
        assert EvidenceSource.CODE.value in typo_sources
        assert EvidenceSource.LOG.value in typo_sources
        assert any(row["ref"].endswith("OrderController.java") for row in typo["entries"])
        log_rows = [row for row in typo["entries"] if row["source"] == "log"]
        assert len(log_rows) == 1
        assert TYPO in log_rows[0]["snippet"]
        assert "does not exist" in log_rows[0]["snippet"]
        assert all(row["tenant_id"] == TENANT for row in typo["entries"])
        for family in ("table", "catalog"):
            misses = [m for m in typo["misses"] if m["source"] == family]
            assert misses and misses[0]["reason"] == "empty"
        agreed = agree_pull.json()
        agreed_sources = {row["source"] for row in agreed["entries"]}
        assert EvidenceSource.CODE.value in agreed_sources
        assert EvidenceSource.TABLE.value in agreed_sources
        assert EvidenceSource.CATALOG.value in agreed_sources
        assert EvidenceSource.LOG.value in agreed_sources
        catalog_refs = [row["ref"] for row in agreed["entries"] if row["source"] == "catalog"]
        assert "orders" in catalog_refs
    finally:
        asyncio.run(client.close())
