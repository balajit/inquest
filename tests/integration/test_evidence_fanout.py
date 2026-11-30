"""Integration: fanned-out gateway through HTTP with real C05 plus faked live families."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import SecretStr

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import RevisionScope, TableRef, TableSchema
from inquest.code_intel.search import CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.edge.app import EdgeServices, create_app
from inquest.edge.enforcement import SessionState
from inquest.evidence.fanout import FannedOutEvidenceGateway, GatewayProviders
from inquest.evidence.model import EvidenceSource
from inquest.runtime.checkout import read_checkout
from inquest.runtime.db import DatabaseDialect, DatasourceRef
from inquest.runtime.logs import InMemoryLogSearchService, LogHit
from tests.doubles import AllowAllGrants, DenyAllGrants, ScriptedCatalog
from tests.integration.conftest import TENANT, running_server


def _fanout_providers(grants=None, config=None, corpus=None):  # type: ignore[no-untyped-def]
    grants = grants or AllowAllGrants()
    if corpus is None:
        root = Path(__file__).resolve().parents[1] / "fixtures" / "c05" / "sample-python"
        corpus = read_checkout(root)
    return GatewayProviders(
        grants=grants,
        code_search=CodeSearchService(),
        code_facts=CodeFactsService(),
        code_tables=CodeTableLinkService(),
        log_search=InMemoryLogSearchService(
            hits=[
                LogHit(
                    id="1",
                    index="app",
                    timestamp=datetime(2026, 1, 1, tzinfo=UTC),
                    message="checkout failed for offer",
                    tenant_id=TENANT,
                    fields={},
                )
            ]
        ),
        catalog=ScriptedCatalog(
            TableSchema(
                table_ref=TableRef(datasource_id="shop", table_name="orders"),
                columns=(),
                primary_key=(),
                foreign_keys=(),
            ),
            tenant_id=TENANT,
            datasource_id="shop",
        ),
        corpus=corpus,
        scope=RevisionScope(repo_ref="checkout", revision="worktree"),
        table_datasource_id="shop",
        log_index="app",
        config=config,
        catalog_sources=(
            DatasourceRef(
                datasource_id="shop",
                dialect=DatabaseDialect.POSTGRESQL,
                dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
            ),
        ),
    )


def _fanout_app(grants=None, config=None, corpus=None):  # type: ignore[no-untyped-def]
    root = Path(__file__).resolve().parents[1] / "fixtures" / "c05" / "sample-python"
    providers = _fanout_providers(grants=grants, config=config, corpus=corpus)
    return create_app(
        EdgeServices(
            code_search=CodeSearchService(),
            log_search=providers.log_search,
            catalog=providers.catalog,
            evidence=FannedOutEvidenceGateway(providers),
            checkout_root=root,
        ),
        enforce_auth=False,
        test_session=SessionState(user_id="integration-test", tenant_id="t", is_root=True),
    )


def test_evidence_fanout_joins_code_log_catalog() -> None:
    """Fanned-out pull serves code, log, and catalog rows with table empty on py-only checkout."""
    with running_server(_fanout_app()) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve",
            json={"tenant_id": TENANT, "query": "checkout"},
            timeout=30.0,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    sources = {row["source"] for row in body["entries"]}
    assert EvidenceSource.CODE.value in sources
    assert EvidenceSource.LOG.value in sources
    table_misses = [m for m in body["misses"] if m["source"] == "table"]
    assert table_misses and table_misses[0]["reason"] == "empty"


def test_evidence_fanout_refusal_stays_a_miss() -> None:
    """Denied grants across families surface as misses inside a 200."""
    with running_server(_fanout_app(grants=DenyAllGrants())) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve",
            json={"tenant_id": TENANT, "query": "checkout"},
            timeout=30.0,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["entries"] == []
    code_misses = [m for m in body["misses"] if m["source"] == "code"]
    assert code_misses and code_misses[0]["reason"].startswith("ungranted:")


def test_evidence_fanout_serves_config_family(snapshot_pool) -> None:  # type: ignore[no-untyped-def]
    """CONFIG rows cite path:key with masked secrets over a real snapshot store.

    Direct gateway proof: the HTTP retrieve route 503s without auth services
    on pristine HEAD too, so this exercises the real store plus real fanout
    without the broken route layer.
    """
    import asyncio

    from inquest.code_intel.resources import CodeConfigDocument
    from inquest.evidence.model import EvidenceRequest
    from inquest.runtime.checkout import CheckoutCorpus
    from inquest.runtime.persistence.stores import DbConfigSnapshotStore

    corpus = CheckoutCorpus(
        configs=(
            CodeConfigDocument(
                path="application.yaml",
                text="checkout:\n  limit: 25\ndb:\n  password: s3cret\n",
            ),
        )
    )
    providers = _fanout_providers(config=DbConfigSnapshotStore(snapshot_pool), corpus=corpus)
    gateway = FannedOutEvidenceGateway(providers)
    result = asyncio.run(gateway.retrieve(EvidenceRequest(tenant_id=TENANT, query="application")))
    assert not [m for m in result.misses if m.source == "config"], result.misses
    config_rows = [row for row in result.entries if row.source == "config"]
    assert config_rows
    by_ref = {row.ref: row.snippet for row in config_rows}
    assert by_ref["application.yaml:checkout.limit"] == "25"
    assert by_ref["application.yaml:db.password"] == "***"
    assert not any("s3cret" in row.snippet for row in config_rows)
