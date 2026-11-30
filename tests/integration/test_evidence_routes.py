"""Integration: gateway retrieval plus static/live catalog agreement."""

import httpx

from inquest.evidence.model import EvidenceRow, EvidenceSource
from tests.integration.conftest import SHOP_DDL, TENANT, make_app, running_server


def _gateway_rows() -> list:
    return [
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.CODE,
            datasource_id="shop",
            ref="shop/service.py",
            snippet="def checkout",
            score=2.0,
        ),
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.TABLE,
            datasource_id="shop",
            ref="orders",
            snippet="orders",
            score=1.0,
        ),
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.CATALOG,
            datasource_id="shop",
            ref="orders",
            snippet="orders",
            score=None,
        ),
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.CONFIG,
            datasource_id="shop",
            ref="application.yaml:server.port",
            snippet="8080",
            score=None,
        ),
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.LOG,
            datasource_id="logs",
            ref="logs-t-app",
            snippet="checkout failed",
            score=1.0,
        ),
        EvidenceRow(
            tenant_id=TENANT,
            source=EvidenceSource.ROW,
            datasource_id="shop",
            ref="orders:1",
            snippet="id=1, offer_id=28000",
        ),
    ]


def test_evidence_retrieve_joins_families() -> None:
    """One query returns rows from every consulted family with no misses."""
    with running_server(make_app(evidence_rows=_gateway_rows())) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve", json={"tenant_id": TENANT, "query": ""}, timeout=30.0
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["collected_total"] == 6
    assert {row["source"] for row in body["entries"]} == {
        "code",
        "table",
        "catalog",
        "config",
        "log",
        "row",
    }
    assert body["misses"] == []


def test_evidence_missing_family_reports_miss() -> None:
    """A query matching nothing in a family records a miss, not silence."""
    with running_server(make_app(evidence_rows=_gateway_rows())) as base:
        response = httpx.post(
            f"{base}/v1/evidence/retrieve",
            json={"tenant_id": TENANT, "query": "zzz-no-such-term", "sources": ["log"]},
            timeout=30.0,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["entries"] == []
    assert body["misses"][0]["source"] == "log"
    assert body["misses"][0]["reason"] == "empty"


def test_ddl_fixture_links_inline_ops() -> None:
    """The checked-in shop schema links ops the way the gateway will consume it."""
    from inquest.code_intel import (
        CodeDdlDocument,
        CodeTableLinkRequest,
        DbOperation,
        DbOperationRef,
        OutcomeStatus,
        RevisionScope,
        SymbolRef,
        TableRef,
        link_tables,
    )

    scope = RevisionScope(repo_ref="fixture-repo", revision="abc123")
    ref = SymbolRef(
        scope=scope,
        path="shop/service.py",
        qualified_name="shop.service.checkout",
        kind="function",
    )
    ops = [
        DbOperationRef(
            symbol_ref=ref,
            table_ref=TableRef(datasource_id="shop", table_name=name),
            operation=DbOperation.SELECT,
            confidence=OutcomeStatus.RESOLVED,
        )
        for name in ("product", "orders", "ghost_table")
    ]
    result = link_tables(
        CodeTableLinkRequest(
            scope=scope,
            ddl_documents=[CodeDdlDocument(path="shop_schema.sql", text=SHOP_DDL.read_text())],
            operations=ops,
            datasource_id="shop",
        )
    )
    assert {t.table_ref.table_name for t in result.tables} == {"product", "orders"}
    assert [op.table_ref.table_name for op in result.linked] == ["product", "orders"]
    assert result.unlinked_tables == ["ghost_table"]


def test_static_catalog_shape() -> None:
    """Fixture DDL parses to keyed tables with the orders→product edge intact."""
    from inquest.code_intel import parse_ddl

    static = parse_ddl(SHOP_DDL.read_text(), "shop")
    assert {t.table_ref.table_name for t in static} == {"product", "orders"}
    assert all(t.primary_key for t in static)
    orders = next(t for t in static if t.table_ref.table_name == "orders")
    assert any(fk.ref_table == "product" for fk in orders.foreign_keys)
