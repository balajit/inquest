"""Integration: diagnostic SQL through real Crystal MCP servers, both transports.

The shopboot stack boots its own PG; Crystal sidecars (stdio spawned per
test, SSE as a sidecar container) front it. The typo pull fails loud through
the verbatim path while the fanned-out pull joins code plus live rows.
"""

from __future__ import annotations

import subprocess
import time

import httpx
import pytest
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.edge.app import EdgeServices, create_app
from inquest.edge.enforcement import SessionState
from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
from inquest.evidence.model import EvidenceSource
from inquest.foundation.mcp import McpExecutionError, SseMcpCaller, StdioMcpCaller
from inquest.runtime.checkout import read_checkout
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import DatabaseDialect, DatasourceRef
from inquest.runtime.diagnostics import DiagnosticQuestion, DiagnosticRunner
from inquest.runtime.elastic import build_caller
from inquest.runtime.mcp import (
    CrystalAdapter,
)
from inquest.runtime.persistence.stores import DbCatalogStore
from inquest.runtime.services import (
    build_database_catalog_service,
    build_db_query_bank_store,
    build_elastic_log_search_service,
)
from tests.doubles import AllowAllGrants
from tests.integration.conftest import TENANT, running_server


def _catalog_sources(pg_dsn: str) -> tuple[DatasourceRef, ...]:
    return (
        DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr(pg_dsn),
        ),
    )


TYPO = "orderss"
CRYSTAL_IMAGE = "crystaldba/postgres-mcp:latest"
CRYSTAL_ARGS = ["--access-mode", "restricted"]


def _stdio_portal(stack: dict[str, object]) -> tuple[CrystalAdapter, StdioMcpCaller]:
    """Crystal over stdio: a fresh container per caller, torn down with it."""
    caller = StdioMcpCaller(
        "docker",
        [
            "run",
            "-i",
            "--rm",
            "--network",
            str(stack["network"]),
            "-e",
            f"DATABASE_URI=postgresql://shop:shop@{stack['pg_alias']}:5432/shop",
            CRYSTAL_IMAGE,
            *CRYSTAL_ARGS,
        ],
    )
    return CrystalAdapter(caller, "crystal-stdio"), caller


class _SseSidecar:
    """Crystal SSE sidecar on the stack network with a published port."""

    def __init__(self, stack: dict[str, object], suffix: str) -> None:
        import socket

        self._stack = stack
        self.name = f"{stack['network']}-crystal-{suffix}"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = int(sock.getsockname()[1])

    def start(self) -> _SseSidecar:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.name,
                "--network",
                str(self._stack["network"]),
                "-p",
                f"127.0.0.1:{self.port}:8000",
                "-e",
                f"DATABASE_URI=postgresql://shop:shop@{self._stack['pg_alias']}:5432/shop",
                CRYSTAL_IMAGE,
                *CRYSTAL_ARGS,
                "--transport",
                "sse",
                "--sse-host",
                "0.0.0.0",
                "--sse-port",
                "8000",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        # A healthy SSE endpoint holds the stream open: the first frame (or a
        # connected-but-quiet stream) means ready. Never expect it to close.
        import httpx as _httpx

        deadline = time.time() + 90.0
        while time.time() < deadline:
            try:
                with _httpx.stream(
                    "GET",
                    f"http://127.0.0.1:{self.port}/sse",
                    timeout=_httpx.Timeout(5.0, read=3.0),
                ) as response:
                    if response.status_code != 200:
                        raise RuntimeError(f"sse status={response.status_code}")
                    for _ in response.iter_text():
                        return self
                    return self
            except Exception:
                time.sleep(2.0)
        raise RuntimeError("crystal SSE sidecar never healthy")

    def stop(self) -> None:
        subprocess.run(("docker", "rm", "-f", self.name), capture_output=True, timeout=120)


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


@pytest.mark.parametrize("transport", ["stdio", "sse"])
def test_crystal_round_trip_both_transports(shopboot_stack, transport) -> None:  # type: ignore[no-untyped-def]
    """SELECT rows come back structured; the typo fails fast as a verdict."""
    import asyncio

    if transport == "sse":
        sidecar = _SseSidecar(shopboot_stack, "roundtrip").start()
        try:
            adapter = CrystalAdapter(
                SseMcpCaller(f"http://127.0.0.1:{sidecar.port}"), "crystal-sse"
            )
            result = asyncio.run(adapter.execute_text("SELECT id, offer_id FROM orders", 30.0))
            assert any(row.get("offer_id") == 28000 for row in result.rows)
            with pytest.raises(McpExecutionError, match="does not exist"):
                asyncio.run(adapter.execute_text(f"SELECT id FROM {TYPO}", 30.0))
        finally:
            sidecar.stop()
    else:
        adapter, caller = _stdio_portal(shopboot_stack)
        try:
            result = asyncio.run(adapter.execute_text("SELECT id, offer_id FROM orders", 30.0))
            assert any(row.get("offer_id") == 28000 for row in result.rows)
            with pytest.raises(McpExecutionError, match="does not exist"):
                asyncio.run(adapter.execute_text(f"SELECT id FROM {TYPO}", 30.0))
        finally:
            asyncio.run(caller.close())


def test_diagnostic_row_family_live_stdio(shopboot_stack, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Typo pull fails loud on verbatim; agreement pull joins code plus live rows."""
    import asyncio
    from pathlib import Path

    from elasticsearch import AsyncElasticsearch

    from inquest.runtime import RuntimeConfig

    pg_dsn = str(shopboot_stack["pg_dsn"])
    es_url = str(shopboot_stack["es_url"])
    app_base = str(shopboot_stack["app_base"])
    checkout_dir = Path(str(shopboot_stack["checkout_dir"]))

    buggy = httpx.get(f"{app_base}/orders-buggy", headers={"X-Tenant": TENANT}, timeout=30.0)
    assert buggy.status_code == 500
    _wait_es_doc(es_url, str(shopboot_stack["es_index_base"]), TYPO)

    client = AsyncElasticsearch(es_url, request_timeout=10)
    try:
        log_search = build_elastic_log_search_service(
            RuntimeConfig(hosts=es_url), build_caller(client, 5.0)
        )
        catalog = build_database_catalog_service(AllowAllGrants(), DbCatalogStore(snapshot_pool))
        qb_store = build_db_query_bank_store(snapshot_pool)
        corpus = read_checkout(checkout_dir)
        adapter, stdio_caller = _stdio_portal(shopboot_stack)
        try:
            runner = DiagnosticRunner(
                AllowAllGrants(),
                catalog,
                CodeFactsService(),
                {"shop": adapter},
                {"shop": "crystal-it"},
                qb_store,
                DiagnosticQueryConfig(base_delay_s=0.1, jitter_s=0.1),
            )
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
                catalog_sources=_catalog_sources(pg_dsn),
                diagnostic=runner,
                diagnostic_sources=_catalog_sources(pg_dsn),
            )
            app = create_app(
                EdgeServices(
                    code_search=CodeSearchService(),
                    log_search=log_search,
                    catalog=catalog,
                    evidence=FannedOutEvidenceGateway(providers),
                    checkout_root=checkout_dir,
                ),
                enforce_auth=False,
                test_session=SessionState(
                    user_id="integration-test", tenant_id=TENANT, is_root=True
                ),
            )
            with running_server(app) as url:
                typo_pull = httpx.post(
                    f"{url}/v1/evidence/retrieve",
                    json={"tenant_id": TENANT, "query": TYPO, "limit": 50},
                    timeout=180.0,
                )
                assert typo_pull.status_code == 200, typo_pull.text
                agree_pull = httpx.post(
                    f"{url}/v1/evidence/retrieve",
                    json={"tenant_id": TENANT, "query": "offer", "limit": 50},
                    timeout=180.0,
                )
                assert agree_pull.status_code == 200, agree_pull.text
            typo = typo_pull.json()
            typo_sources = {row["source"] for row in typo["entries"]}
            assert EvidenceSource.CODE.value in typo_sources
            assert EvidenceSource.LOG.value in typo_sources
            assert any(row["ref"].endswith("OrderController.java") for row in typo["entries"])
            row_misses = [m for m in typo["misses"] if m["source"] == "row"]
            assert row_misses and row_misses[0]["reason"] == "empty"
            agreed = agree_pull.json()
            agreed_sources = {row["source"] for row in agreed["entries"]}
            assert agreed_sources == {"code", "table", "catalog", "log", "row"}
            row_rows = [row for row in agreed["entries"] if row["source"] == "row"]
            assert row_rows
            assert all(row["tenant_id"] == TENANT for row in agreed["entries"])
            verbatim = asyncio.run(
                runner.ask(
                    DiagnosticQuestion(tenant_id=TENANT, datasource_id="shop", query_terms=()),
                    corpus=corpus,
                    scope=RevisionScope(repo_ref="shopboot", revision="worktree"),
                    sources=list(providers.diagnostic_sources),
                    row_limit=10,
                    verbatim_sql=f"SELECT id, offer_id FROM {TYPO}",
                )
            )
            assert len(verbatim.rows) == 1
            assert "does not exist" in verbatim.rows[0].snippet
            assert TYPO in verbatim.rows[0].snippet
        finally:
            asyncio.run(stdio_caller.close())
    finally:
        asyncio.run(client.close())


def test_diagnostic_temporal_window_live_stdio(shopboot_stack, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Incident-date terms plan window/max plans against live temporal rows.

    The orders table carries a fixed effective window, so a June incident date
    matches live while the same pull with an incident timestamp degrades to
    partial — no flashback here, so currency can never be proved.
    """
    import asyncio
    from datetime import UTC, datetime

    from inquest.code_intel.model import (
        DbOperation,
        DbOperationRef,
        OutcomeStatus,
        SymbolRef,
        TableRef,
    )
    from inquest.runtime.checkout import CheckoutCorpus
    from inquest.runtime.persistence.stores import DbCatalogStore
    from inquest.runtime.services import build_database_catalog_service

    pg_dsn = str(shopboot_stack["pg_dsn"])
    scope = RevisionScope(repo_ref="shopboot", revision="worktree")
    touchpoint = DbOperationRef(
        symbol_ref=SymbolRef(
            scope=scope,
            path="shop/orders.py",
            qualified_name="shop#orders",
            kind="other",
        ),
        table_ref=TableRef(datasource_id="shop", table_name="orders"),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.RESOLVED,
    )
    catalog = build_database_catalog_service(AllowAllGrants(), DbCatalogStore(snapshot_pool))
    qb_store = build_db_query_bank_store(snapshot_pool)
    adapter, stdio_caller = _stdio_portal(shopboot_stack)
    try:
        runner = DiagnosticRunner(
            AllowAllGrants(),
            catalog,
            CodeFactsService(),
            {"shop": adapter},
            {"shop": "crystal-it"},
            qb_store,
            DiagnosticQueryConfig(base_delay_s=0.1, jitter_s=0.1),
        )
        sources = list(_catalog_sources(pg_dsn))
        question = DiagnosticQuestion(
            tenant_id=TENANT,
            datasource_id="shop",
            query_terms=("orders", "2024-06-01"),
            touchpoints=(touchpoint,),
        )
        live = asyncio.run(
            runner.ask(
                question,
                corpus=CheckoutCorpus(),
                scope=scope,
                sources=sources,
                row_limit=10,
            )
        )
        assert live.partial is False
        assert live.note == ""
        assert live.rows, "expected the effective window to match live"
        # Crystal returns one opaque output cell holding the row repr, so the
        # proof is substring over that envelope: the temporal columns the
        # window pull projected are present in what live returned.
        assert any("valid_from" in row.snippet and "valid_to" in row.snippet for row in live.rows)
        assert all(row.evaluated_at is not None for row in live.rows)
        stale = asyncio.run(
            runner.ask(
                DiagnosticQuestion(
                    tenant_id=TENANT,
                    datasource_id="shop",
                    query_terms=("orders", "2024-06-01"),
                    touchpoints=(touchpoint,),
                    as_of=datetime(2024, 1, 1, tzinfo=UTC),
                ),
                corpus=CheckoutCorpus(),
                scope=scope,
                sources=sources,
                row_limit=10,
            )
        )
        assert stale.partial is True
        assert "flashback" in stale.note
        assert stale.rows, "partial still returns the live rows it did read"
    finally:
        asyncio.run(stdio_caller.close())
