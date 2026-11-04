"""Integration: reasoning loop drives a live investigation end to end.

The loop runs six turns against the bootable shopboot stack with a scripted
provider: pull live evidence, remember a hypothesis, then draft cited, partial,
and uncited claims against rows the loop itself pulled. The claim citations
name live refs discovered through the same gateway the loop consults.
"""

from __future__ import annotations

import json
import time

import httpx
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
from inquest.evidence.model import EvidenceRequest, EvidenceSource
from inquest.foundation.mcp import StdioMcpCaller
from inquest.profiles.model import SubjectRef, TenantProfile
from inquest.reasoning.compiler import ContextCompilerService
from inquest.reasoning.config import ReasoningConfig
from inquest.reasoning.loop import TurnLoopService
from inquest.reasoning.model import (
    ProviderCompletion,
    ProviderPrompt,
    TurnRequest,
)
from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
from inquest.runtime import RuntimeConfig
from inquest.runtime.checkout import read_checkout
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import DatabaseDialect, DatasourceRef
from inquest.runtime.diagnostics import DiagnosticRunner
from inquest.runtime.elastic import build_caller
from inquest.runtime.mcp import CrystalAdapter
from inquest.runtime.persistence.stores import DbCatalogStore
from inquest.runtime.services import (
    build_database_catalog_service,
    build_db_query_bank_store,
    build_elastic_log_search_service,
)
from tests.doubles import AllowAllGrants, PresetProfiles, ScriptedMemory
from tests.integration.conftest import TENANT

TYPO = "orderss"
CRYSTAL_IMAGE = "crystaldba/postgres-mcp:latest"
CRYSTAL_ARGS = ["--access-mode", "restricted"]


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


class _QueueProvider:
    """ProviderPort fake serving one canned completion per turn, in order."""

    def __init__(self, *completions: str) -> None:
        self._queue = list(completions)
        self.executed: list[ProviderPrompt] = []

    async def complete(self, prompt: ProviderPrompt) -> ProviderCompletion:
        """Pop the next completion. Empty queue is a test bug, fails loud."""
        self.executed.append(prompt)
        content = self._queue.pop(0)
        return ProviderCompletion(
            content=content, tokens_used=10, stop_reason="stop", provider="queued"
        )


def _turn(index: int, query: str, investigation_id: str = "live-1") -> TurnRequest:
    return TurnRequest(
        tenant_id=TENANT,
        investigation_id=investigation_id,
        frame_id="f",
        frame_version="v1",
        turn_index=index,
        query=query,
    )


def test_reasoning_turn_live_end_to_end(shopboot_stack, snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """Six scripted turns, live evidence, cited/partial/uncited claims, replay."""
    import asyncio
    from pathlib import Path

    from elasticsearch import AsyncElasticsearch

    pg_dsn = str(shopboot_stack["pg_dsn"])
    es_url = str(shopboot_stack["es_url"])
    app_base = str(shopboot_stack["app_base"])
    checkout_dir = Path(str(shopboot_stack["checkout_dir"]))

    buggy = httpx.get(f"{app_base}/orders-buggy", headers={"X-Tenant": TENANT}, timeout=30.0)
    assert buggy.status_code == 500
    _wait_es_doc(es_url, str(shopboot_stack["es_index_base"]), TYPO)

    client = AsyncElasticsearch(es_url, request_timeout=10)
    stdio_caller = StdioMcpCaller(
        "docker",
        [
            "run",
            "-i",
            "--rm",
            "--network",
            str(shopboot_stack["network"]),
            "-e",
            f"DATABASE_URI=postgresql://shop:shop@{shopboot_stack['pg_alias']}:5432/shop",
            CRYSTAL_IMAGE,
            *CRYSTAL_ARGS,
        ],
    )
    try:
        log_search = build_elastic_log_search_service(
            RuntimeConfig(hosts=es_url), build_caller(client, 5.0)
        )
        catalog = build_database_catalog_service(AllowAllGrants(), DbCatalogStore(snapshot_pool))
        qb_store = build_db_query_bank_store(snapshot_pool)
        corpus = read_checkout(checkout_dir)
        adapter = CrystalAdapter(stdio_caller, "crystal-it")
        runner = DiagnosticRunner(
            AllowAllGrants(),
            catalog,
            CodeFactsService(),
            {"shop": adapter},
            {"shop": "crystal-it"},
            qb_store,
            DiagnosticQueryConfig(base_delay_s=0.1, jitter_s=0.1),
        )
        source = DatasourceRef(
            datasource_id="shop",
            dialect=DatabaseDialect.POSTGRESQL,
            dsn=SecretStr(pg_dsn),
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
            catalog_sources=(source,),
            catalog_table_allowlist=("product", "orders"),
            diagnostic=runner,
            diagnostic_sources=(source,),
        )
        gateway = FannedOutEvidenceGateway(providers)

        async def scenario() -> None:
            pre = await gateway.retrieve(EvidenceRequest(tenant_id=TENANT, query="offer", limit=50))
            row_refs = [row.ref for row in pre.entries if row.source is EvidenceSource.ROW]
            assert row_refs, "diagnostic ROW family yielded nothing live"
            catalog_refs = [row.ref for row in pre.entries if row.source is EvidenceSource.CATALOG]
            assert "orders" in catalog_refs

            turns = DbTurnStore(snapshot_pool)
            claims = DbClaimStore(snapshot_pool)
            provider = _QueueProvider(
                json.dumps({"action": "pull_evidence", "query_terms": ["offer"]}),
                json.dumps(
                    {
                        "action": "write_memory",
                        "region": "working",
                        "hypotheses": [
                            {
                                "id": "h1",
                                "statement": "typo orderss is the root cause",
                                "confidence": "high",
                            }
                        ],
                    }
                ),
                json.dumps(
                    {
                        "action": "draft_claim",
                        "statement": "orders row is live",
                        "citations": [
                            {
                                "source": "row",
                                "datasource_id": "shop",
                                "ref": row_refs[0],
                            }
                        ],
                    }
                ),
                json.dumps(
                    {
                        "action": "draft_claim",
                        "statement": "orders cataloged but ghost missing",
                        "citations": [
                            {
                                "source": "catalog",
                                "datasource_id": "shop",
                                "ref": "orders",
                            },
                            {"source": "catalog", "datasource_id": "shop", "ref": "ghost"},
                        ],
                    }
                ),
                json.dumps({"action": "draft_claim", "statement": "hunch"}),
                json.dumps({"action": "abstain", "done": True}),
            )
            service = TurnLoopService(
                provider=provider,
                compiler=ContextCompilerService(),
                memory=ScriptedMemory(),
                evidence=gateway,
                profiles=PresetProfiles(
                    TenantProfile(
                        tenant_id=TENANT,
                        name="default",
                        revision="r1",
                        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                    )
                ),
                turns=turns,
                claims=claims,
                config=ReasoningConfig(),
            )
            queries = ["offer", "", "offer", "offer", "", ""]
            results = [
                await service.run_turn(_turn(index, query)) for index, query in enumerate(queries)
            ]
            assert [result.action.value for result in results] == [
                "pull_evidence",
                "write_memory",
                "draft_claim",
                "draft_claim",
                "draft_claim",
                "abstain",
            ]
            assert results[-1].done is True
            stored = await claims.list_for_investigation(TENANT, "live-1")
            assert [claim.provability.value for claim in stored] == [
                "cited",
                "partial",
                "uncited",
            ]
            assert stored[0].citations[0].ref == row_refs[0]
            replayed = await service.run_turn(_turn(2, "offer"))
            assert replayed == results[2]
            assert len(provider.executed) == 6
            assert len(await turns.list_for_investigation(TENANT, "live-1")) == 6

        asyncio.run(scenario())
    finally:
        asyncio.run(stdio_caller.close())
        asyncio.run(client.close())
