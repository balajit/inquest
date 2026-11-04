"""C08 slice-2 tests: lookup banking re-pulls cited rows as the current tenant."""

from __future__ import annotations

import asyncio

from inquest.evidence.model import EvidenceRow, EvidenceSource
from inquest.intake.lookup import RunLookupService
from inquest.intake.services import build_intake_services
from inquest.reasoning.model import ClaimCitation, ClaimDraft
from tests.doubles import ScriptedClaimSource, ScriptedEvidence, assert_claim_source_port_contract


def _claim(
    tenant: str = "t",
    investigation: str = "old-run",
    *citations: ClaimCitation,
) -> ClaimDraft:
    return ClaimDraft(
        tenant_id=tenant,
        investigation_id=investigation,
        statement="orders broke",
        citations=citations,
    )


def _citation(
    ref: str,
    source: EvidenceSource = EvidenceSource.TABLE,
    datasource: str = "shop",
) -> ClaimCitation:
    return ClaimCitation(source=source, datasource_id=datasource, ref=ref)


def _row(
    tenant: str = "t",
    ref: str = "orders",
    source: EvidenceSource = EvidenceSource.TABLE,
    datasource: str = "shop",
) -> EvidenceRow:
    return EvidenceRow(
        tenant_id=tenant,
        source=source,
        datasource_id=datasource,
        ref=ref,
        snippet="id, offer_id",
    )


def test_claim_source_contract_holds() -> None:
    """Shared claim source shape passes for the scripted fake."""
    assert_claim_source_port_contract(ScriptedClaimSource)


def test_lookup_banks_cited_rows() -> None:
    """Cited refs re-pulled as the current tenant return banked rows."""
    claims = ScriptedClaimSource(_claim("t", "old-run", _citation("orders")))
    evidence = ScriptedEvidence(_row("t", "orders"))
    service = RunLookupService(claims=claims, evidence=evidence)
    result = asyncio.run(service.lookup("t", "old-run"))
    assert result.found is True
    assert [row.ref for row in result.rows] == ["orders"]
    assert result.missing == ()


def test_lookup_missing_run_records_not_found() -> None:
    """Unresolvable runs yield no rows and found False, never an error."""
    service = RunLookupService(claims=ScriptedClaimSource(), evidence=ScriptedEvidence())
    result = asyncio.run(service.lookup("t", "missing-run"))
    assert result.found is False
    assert result.rows == ()
    assert result.missing == ()


def test_lookup_cross_tenant_claims_stay_hidden() -> None:
    """Claims staged for another tenant never surface to this tenant."""
    claims = ScriptedClaimSource(_claim("t", "old-run", _citation("orders")))
    evidence = ScriptedEvidence(_row("t", "orders"))
    service = RunLookupService(claims=claims, evidence=evidence)
    result = asyncio.run(service.lookup("other", "old-run"))
    assert result.found is False
    assert result.rows == ()


def test_lookup_cross_tenant_rows_become_absence() -> None:
    """A leaked row for another tenant yields absence, not an inference."""
    claims = ScriptedClaimSource(_claim("t", "old-run", _citation("orders")))
    evidence = ScriptedEvidence(_row("other", "orders"))
    service = RunLookupService(claims=claims, evidence=evidence)
    result = asyncio.run(service.lookup("t", "old-run"))
    assert result.found is True
    assert result.rows == ()
    assert result.missing == ("table:shop:orders",)


def test_lookup_deleted_rows_become_absence() -> None:
    """Gone data records explicit per-ref absence."""
    claims = ScriptedClaimSource(
        _claim("t", "old-run", _citation("orders"), _citation("missing-table"))
    )
    evidence = ScriptedEvidence(_row("t", "orders"))
    service = RunLookupService(claims=claims, evidence=evidence)
    result = asyncio.run(service.lookup("t", "old-run"))
    assert result.found is True
    assert [row.ref for row in result.rows] == ["orders"]
    assert result.missing == ("table:shop:missing-table",)


def test_lookup_dedups_repeated_citations() -> None:
    """The same citation across two claims banks once."""
    citation = _citation("orders")
    claims = ScriptedClaimSource(
        _claim("t", "old-run", citation),
        _claim("t", "old-run", citation),
    )
    evidence = ScriptedEvidence(_row("t", "orders"))
    service = RunLookupService(claims=claims, evidence=evidence)
    result = asyncio.run(service.lookup("t", "old-run"))
    assert len(result.rows) == 1
    assert result.missing == ()


def test_lookup_gateway_failure_becomes_absence() -> None:
    """A failed re-pull records absence instead of failing the lookup."""

    class _FailingEvidence:
        async def retrieve(self, request: object) -> object:
            raise TimeoutError("down")

    claims = ScriptedClaimSource(_claim("t", "old-run", _citation("orders")))
    service = RunLookupService(claims=claims, evidence=_FailingEvidence())  # type: ignore[arg-type]
    result = asyncio.run(service.lookup("t", "old-run"))
    assert result.found is True
    assert result.rows == ()
    assert result.missing == ("table:shop:orders",)


def test_builder_wires_lookup_service() -> None:
    """The composition root builds a working lookup service."""
    service = build_intake_services(ScriptedClaimSource(), ScriptedEvidence())
    assert isinstance(service, RunLookupService)
