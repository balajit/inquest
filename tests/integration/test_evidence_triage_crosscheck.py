"""Integration: one tenant pull where code, live catalog, and logs agree.

Static DDL claims three tables; the live staging catalog holds two; the
missing ghost proves stale-schema handling per family. The scratch ES index
seeds an identical message for another tenant to prove cross-tenant noise
stays out of the pull.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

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


def _names() -> tuple[str, str, str]:
    suffix = uuid.uuid4().hex[:8]
    return (
        f"inquest_it_product_{suffix}",
        f"inquest_it_orders_{suffix}",
        f"inquest_it_ghost_{suffix}",
    )


async def _create_scratch(dsn: str, product: str, orders: str) -> None:
    engine = create_async_engine(dsn)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(f"CREATE TABLE {product} (id INTEGER PRIMARY KEY, offer_id INTEGER)")
            )
            await conn.execute(
                text(
                    f"CREATE TABLE {orders} "
                    f"(id INTEGER PRIMARY KEY, offer_id INTEGER "
                    f"REFERENCES {product} (id))"
                )
            )
    finally:
        await engine.dispose()


async def _drop_scratch(dsn: str, product: str, orders: str) -> None:
    engine = create_async_engine(dsn)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP TABLE IF EXISTS {orders}"))
            await conn.execute(text(f"DROP TABLE IF EXISTS {product}"))
    finally:
        await engine.dispose()


def _write_checkout(root: object, product: str, orders: str, ghost: str) -> None:
    from pathlib import Path

    base = Path(str(root))
    base.mkdir(parents=True, exist_ok=True)
    (base / "shop.py").write_text(
        "def checkout_offer():\n"
        "    '''Checkout offer flow over the shop tables.'''\n"
        "    return 'offer'\n",
        encoding="utf-8",
    )
    (base / "schema.sql").write_text(
        f"CREATE TABLE {product} (id INTEGER PRIMARY KEY, offer_id INTEGER);\n"
        f"CREATE TABLE {orders} (\n"
        f"    id INTEGER PRIMARY KEY,\n"
        f"    offer_id INTEGER REFERENCES {product} (id)\n"
        ");\n"
        f"CREATE TABLE {ghost} (id INTEGER PRIMARY KEY, note TEXT);\n",
        encoding="utf-8",
    )


def test_evidence_triage_crosscheck(es_index, pg_dsn, snapshot_pool, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Code, live catalog, and logs agree for one tenant; ghost misses live."""
    from elasticsearch import AsyncElasticsearch

    from inquest.runtime import RuntimeConfig

    host, base = es_index
    product, orders, ghost = _names()
    asyncio.run(_create_scratch(pg_dsn, product, orders))
    client = AsyncElasticsearch(host, request_timeout=10)
    try:
        _write_checkout(tmp_path, product, orders, ghost)
        corpus = read_checkout(tmp_path)
        log_search = build_elastic_log_search_service(
            RuntimeConfig(hosts=host), build_caller(client, 5.0)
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
            scope=RevisionScope(repo_ref="checkout", revision="worktree"),
            table_datasource_id="shop",
            log_index=base,
            catalog_sources=(
                DatasourceRef(
                    datasource_id="shop",
                    dialect=DatabaseDialect.POSTGRESQL,
                    dsn=SecretStr(pg_dsn),
                ),
            ),
            catalog_table_allowlist=(product, orders),
        )
        app = create_app(
            EdgeServices(
                code_search=CodeSearchService(),
                log_search=log_search,
                catalog=catalog,
                evidence=FannedOutEvidenceGateway(providers),
                checkout_root=tmp_path,
            ),
            enforce_auth=False,
            test_session=SessionState(user_id="integration-test", tenant_id="t", is_root=True),
        )
        with running_server(app) as url:
            joined = httpx.post(
                f"{url}/v1/evidence/retrieve",
                json={"tenant_id": TENANT, "query": "offer", "limit": 50},
                timeout=90.0,
            )
            assert joined.status_code == 200, joined.text
            ghost_pull = httpx.post(
                f"{url}/v1/evidence/retrieve",
                json={"tenant_id": TENANT, "query": ghost, "limit": 50},
                timeout=90.0,
            )
            assert ghost_pull.status_code == 200, ghost_pull.text
        body = joined.json()
        sources = {row["source"] for row in body["entries"]}
        assert EvidenceSource.CODE.value in sources
        assert EvidenceSource.TABLE.value in sources
        assert EvidenceSource.CATALOG.value in sources
        assert EvidenceSource.LOG.value in sources
        catalog_refs = [row["ref"] for row in body["entries"] if row["source"] == "catalog"]
        assert orders in catalog_refs
        assert ghost not in catalog_refs
        assert all(row["tenant_id"] == TENANT for row in body["entries"])
        log_rows = [row for row in body["entries"] if row["source"] == "log"]
        assert len(log_rows) == 1
        assert "offer 28000" in log_rows[0]["snippet"]
        ghost_body = ghost_pull.json()
        table_refs = [row["ref"] for row in ghost_body["entries"] if row["source"] == "table"]
        assert ghost in table_refs
        catalog_misses = [miss for miss in ghost_body["misses"] if miss["source"] == "catalog"]
        assert catalog_misses and catalog_misses[0]["reason"] == "empty"
    finally:
        asyncio.run(client.close())
        asyncio.run(_drop_scratch(pg_dsn, product, orders))
