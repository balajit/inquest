"""C04 gateway tests: envelopes, selector order, grants, ceilings, ledger."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from inquest.evidence import (
    EvidenceGatewayPort,
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    InMemoryEvidenceGateway,
    MissedSource,
    MissReasonCode,
    build_evidence_gateway_services,
    select_sources,
)
from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.selector import DEFAULT_ORDER
from inquest.foundation.decoration.interface import BudgetEntry
from inquest.profiles.grants import GrantPort
from inquest.routing.model import ScopeHint
from tests.doubles import (
    AllowAllGrants,
    DenyAllGrants,
    ScriptedEvidence,
    assert_evidence_port_contract,
)
from tests.doubles.fake_ledger import InMemoryLedger


def _row(
    ref: str = "shop.py",
    tenant: str = "t",
    source: EvidenceSource = EvidenceSource.CODE,
    datasource: str = "shop",
    score: float | None = 1.0,
    snippet: str = "checkout failed",
) -> EvidenceRow:
    return EvidenceRow(
        tenant_id=tenant,
        source=source,
        datasource_id=datasource,
        ref=ref,
        snippet=snippet,
        score=score,
    )


def _service(
    grants: GrantPort | None = None, config: EvidenceGatewayConfig | None = None
) -> InMemoryEvidenceGateway:
    (port,) = build_evidence_gateway_services(grants or AllowAllGrants(), config)
    assert isinstance(port, InMemoryEvidenceGateway)
    return port


def test_request_validation() -> None:
    """Tenant identity is mandatory; limits stay positive."""
    with pytest.raises(ValidationError):
        EvidenceRequest(tenant_id="", query="x")
    with pytest.raises(ValidationError):
        EvidenceRequest(tenant_id="t", limit=0)


def test_empty_scope_yields_empty_result() -> None:
    """No rows preloaded is a valid empty page, not an error."""
    result = asyncio.run(_service().retrieve(EvidenceRequest(tenant_id="t")))
    assert isinstance(result, EvidenceResult)
    assert result.entries == () and result.total == 0
    assert result.truncated is False and result.limitation_code is None
    assert {m.source for m in result.misses} == {
        EvidenceSource.CODE,
        EvidenceSource.TABLE,
        EvidenceSource.CATALOG,
        EvidenceSource.CONFIG,
        EvidenceSource.LOG,
        EvidenceSource.ROW,
    }
    assert all(m.reason is MissReasonCode.EMPTY for m in result.misses)


def test_query_filters_and_empty_query_matches_all() -> None:
    """Substring match over ref and snippet; empty query keeps everything granted."""
    service = _service()
    service.preload(_row("shop.py", snippet="checkout failed"))
    service.preload(_row("cart.py", snippet="all green"))
    found = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t", query="checkout")))
    assert [r.ref for r in found.entries] == ["shop.py"]
    assert found.total == 1
    everything = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t")))
    assert everything.total == 2


def test_sources_subset_and_datasource_filter() -> None:
    """Requested families and datasources scope the pull."""
    service = _service()
    service.preload(_row("shop.py", source=EvidenceSource.CODE, datasource="shop"))
    service.preload(_row("logs-app-1", source=EvidenceSource.LOG, datasource="logs"))
    service.preload(_row("orders", source=EvidenceSource.TABLE, datasource="shop"))
    logs_only = asyncio.run(
        service.retrieve(EvidenceRequest(tenant_id="t", sources=(EvidenceSource.LOG,)))
    )
    assert [r.source for r in logs_only.entries] == [EvidenceSource.LOG]
    assert logs_only.misses == ()
    empty_family = asyncio.run(
        service.retrieve(
            EvidenceRequest(
                tenant_id="t", sources=(EvidenceSource.CATALOG,), query="nothing-matches-xyz"
            )
        )
    )
    assert empty_family.entries == ()
    assert {m.source for m in empty_family.misses} == {EvidenceSource.CATALOG}
    shop_only = asyncio.run(
        service.retrieve(EvidenceRequest(tenant_id="t", datasource_ids=("shop",)))
    )
    assert {r.datasource_id for r in shop_only.entries} == {"shop"}
    assert shop_only.total == 2


def test_score_ranking_is_deterministic() -> None:
    """Scored rows first by descending score, unscored last, ref breaks ties."""
    service = _service()
    service.preload(_row("b.py", score=None))
    service.preload(_row("a.py", score=0.5))
    service.preload(_row("c.py", score=2.0))
    service.preload(_row("a2.py", score=2.0))
    result = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t")))
    assert [r.ref for r in result.entries] == ["a2.py", "c.py", "a.py", "b.py"]


def test_truncation_marks_limitation() -> None:
    """Ceilings cut the page and say so; the full count is preserved."""
    service = _service(config=EvidenceGatewayConfig(max_limit=1))
    service.preload(_row("a.py"))
    service.preload(_row("b.py"))
    result = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t", limit=10)))
    assert len(result.entries) == 1
    assert result.total == 2
    assert result.truncated is True
    assert result.limitation_code is not None


def test_grant_refusal_becomes_miss_not_error() -> None:
    """Refused rows are reported per family instead of failing the pull."""
    service = _service(grants=DenyAllGrants())
    service.preload(_row("shop.py"))
    result = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t")))
    assert result.entries == () and result.total == 0
    code_misses = [m for m in result.misses if m.source is EvidenceSource.CODE]
    assert len(code_misses) == 1
    assert code_misses[0].reason is MissReasonCode.UNGRANTED
    assert (
        MissedSource(source=EvidenceSource.LOG, reason=MissReasonCode.EMPTY).reason
        is MissReasonCode.EMPTY
    )


def test_tenants_are_isolated() -> None:
    """Same ref under another tenant is invisible."""
    service = _service()
    service.preload(_row("shop.py", tenant="t"))
    service.preload(_row("shop.py", tenant="other"))
    result = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t")))
    assert result.total == 1
    assert all(r.tenant_id == "t" for r in result.entries)


def test_selector_default_order_and_requested_wins() -> None:
    """Static families first, live systems last; callers can reorder."""
    assert select_sources(None) == (
        EvidenceSource.CODE,
        EvidenceSource.TABLE,
        EvidenceSource.CATALOG,
        EvidenceSource.CONFIG,
        EvidenceSource.LOG,
        EvidenceSource.ROW,
    )
    assert DEFAULT_ORDER[0] is EvidenceSource.CODE
    assert select_sources((EvidenceSource.LOG, EvidenceSource.LOG, EvidenceSource.CODE)) == (
        EvidenceSource.LOG,
        EvidenceSource.CODE,
    )


def test_builder_exposes_port_and_service() -> None:
    """The builder wires grants and config into a port implementation."""
    (port,) = build_evidence_gateway_services(AllowAllGrants())
    assert isinstance(port, EvidenceGatewayPort)
    assert isinstance(port, InMemoryEvidenceGateway)


def test_scope_hints_do_not_change_results() -> None:
    """Hints order fan-out, never admissibility: hinted pulls equal unhinted pulls."""
    service = _service()
    service.preload(_row("shop.py", source=EvidenceSource.CODE, datasource="shop"))
    service.preload(_row("cart.py", source=EvidenceSource.CODE, datasource="cart"))
    plain = asyncio.run(service.retrieve(EvidenceRequest(tenant_id="t")))
    hinted = asyncio.run(
        service.retrieve(
            EvidenceRequest(
                tenant_id="t",
                scope_hints=(ScopeHint(datasource_id="cart", rank=1, reason="name:cart"),),
            )
        )
    )
    assert hinted == plain
    assert hinted.total == 2
    refused = _service(grants=DenyAllGrants())
    refused.preload(_row("shop.py", source=EvidenceSource.CODE, datasource="shop"))
    denied = asyncio.run(
        refused.retrieve(
            EvidenceRequest(
                tenant_id="t",
                scope_hints=(ScopeHint(datasource_id="shop", rank=1, reason="name:shop"),),
            )
        )
    )
    assert denied.entries == ()


def test_contract_holds_for_fake() -> None:
    """Shared gateway contract passes against the scripted fake."""
    assert_evidence_port_contract(lambda: ScriptedEvidence())
    assert isinstance(ScriptedEvidence(), EvidenceGatewayPort)


def test_ledger_accounting_through_builder() -> None:
    """Budgeted wrapper records rows without changing the page."""
    ledger = InMemoryLedger()
    (port,) = build_evidence_gateway_services(AllowAllGrants(), ledger=ledger)
    assert isinstance(port, InMemoryEvidenceGateway)
    port.preload(_row("shop.py"))
    port.preload(_row("cart.py"))
    result = asyncio.run(port.retrieve(EvidenceRequest(tenant_id="t")))
    assert result.total == 2
    assert len(ledger.entries) == 1
    entry: BudgetEntry = ledger.entries[0]
    assert entry.operation == "evidence.retrieve"
    assert entry.ok is True
    assert entry.rows == 2


def test_closed_codes_and_snippet_sanitizer() -> None:
    """Boundary models reject unknown codes and scrub bounded sensitive text."""
    with pytest.raises(ValidationError):
        MissedSource(source=EvidenceSource.CODE, reason="not-a-code")
    with pytest.raises(ValidationError):
        EvidenceResult(limitation_code="not-a-limitation")
    row = _row(snippet="password=s3cret bearer abc.def.ghi " + "x" * 2000)
    assert "s3cret" not in row.snippet
    assert "abc.def.ghi" not in row.snippet
    assert len(row.snippet) <= 1000


@pytest.mark.parametrize(
    ("snippet", "forbidden"),
    [
        ("Authorization: Bearer opaque-token-value", "opaque-token-value"),
        (
            "aUtHoRiZaTiOn: bEaReR eyJheader.payload.signature",
            "eyJheader.payload.signature",
        ),
        ('token: "quoted secret value"', "quoted secret value"),
        ("Authorization = Bearer secret value", "secret value"),
    ],
)
def test_secret_snippets_are_redacted_before_serialization(snippet: str, forbidden: str) -> None:
    """Credential-shaped values do not survive the evidence serialization boundary."""
    row = _row(snippet=snippet)
    assert forbidden not in row.snippet
    assert forbidden not in row.model_dump_json()
