"""Lookup banking: past claims re-pulled as the current tenant.

A lookup never pastes old text as context. It loads the referenced run's
claims, re-pulls each cited ref through the evidence gateway as the current
tenant, and returns banked rows plus explicit per-ref absences. A leaked or
cross-tenant UUID yields zero rows under the tenant predicate and records
absence instead of an inference; a deleted row does the same.
"""

from __future__ import annotations

from inquest.evidence.model import EvidenceGatewayPort, EvidenceRequest, EvidenceRow
from inquest.foundation.context import scoped
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.intake.model import ClaimSourcePort, LookupResult
from inquest.reasoning.model import ClaimCitation

logger = get_logger(__name__)


def _citation_key(citation: ClaimCitation) -> tuple[str, str, str]:
    """Stable dedup key per citation. Tags render from the same triple."""
    return (citation.source.value, citation.datasource_id, citation.ref)


def _citation_tag(citation: ClaimCitation) -> str:
    """One absence entry. Stable, parse-free, joinable only at render."""
    return f"{citation.source.value}:{citation.datasource_id}:{citation.ref}"


class RunLookupService:
    """Bank referenced rows as the current tenant. Absence is explicit."""

    def __init__(self, claims: ClaimSourcePort, evidence: EvidenceGatewayPort) -> None:
        self._claims = claims
        self._evidence = evidence

    @traced("intake.lookup")
    @timed("intake.lookup")
    async def lookup(self, tenant_id: str, investigation_id: str) -> LookupResult:
        """Load claims, re-pull each citation, return banked rows plus absences."""
        with scoped(tenant=tenant_id, investigation=investigation_id):
            return await self._lookup(tenant_id, investigation_id)

    async def _lookup(self, tenant_id: str, investigation_id: str) -> LookupResult:
        """Load claims, re-pull each citation, return banked rows plus absences."""
        logger.debug(
            "intake lookup requested tenant_id=%s investigation_id=%s",
            tenant_id,
            investigation_id,
        )
        stored = await self._claims.list_for_investigation(tenant_id, investigation_id)
        visible = [
            claim
            for claim in stored
            if claim.tenant_id == tenant_id and claim.investigation_id == investigation_id
        ]
        if not visible:
            logger.info(
                "intake lookup completed tenant_id=%s investigation_id=%s "
                "rows=%d missing=%d found=%s",
                tenant_id,
                investigation_id,
                0,
                0,
                False,
            )
            return LookupResult(investigation_id=investigation_id, found=False)
        ordered: list[ClaimCitation] = []
        seen: set[tuple[str, str, str]] = set()
        for claim in visible:
            for citation in claim.citations:
                key = _citation_key(citation)
                if key not in seen:
                    seen.add(key)
                    ordered.append(citation)
        logger.trace(
            "intake lookup citations queued tenant_id=%s investigation_id=%s citations=%d refs=%s",
            tenant_id,
            investigation_id,
            len(ordered),
            bounded([citation.ref for citation in ordered]),
        )
        banked: list[EvidenceRow] = []
        banked_keys: set[tuple[str, str, str]] = set()
        missing: list[str] = []
        missing_keys: set[tuple[str, str, str]] = set()
        for citation in ordered:
            key = _citation_key(citation)
            try:
                result = await self._evidence.retrieve(
                    EvidenceRequest(tenant_id=tenant_id, query=citation.ref, limit=50)
                )
            except Exception:
                logger.warning(
                    "intake lookup pull failed tenant_id=%s ref=%s",
                    tenant_id,
                    citation.ref,
                    exc_info=True,
                )
                if key not in missing_keys:
                    missing_keys.add(key)
                    missing.append(_citation_tag(citation))
                continue
            matched = [
                row
                for row in result.entries
                if row.tenant_id == tenant_id
                and row.source is citation.source
                and row.datasource_id == citation.datasource_id
                and row.ref == citation.ref
            ]
            if matched:
                for row in matched:
                    if key not in banked_keys:
                        banked_keys.add(key)
                        banked.append(row)
            elif key not in missing_keys:
                missing_keys.add(key)
                missing.append(_citation_tag(citation))
        rows = tuple(banked)
        logger.info(
            "intake lookup completed tenant_id=%s investigation_id=%s rows=%d missing=%d found=%s",
            tenant_id,
            investigation_id,
            len(rows),
            len(missing),
            True,
        )
        return LookupResult(
            investigation_id=investigation_id,
            rows=rows,
            missing=tuple(missing),
            found=True,
        )


__all__ = ["RunLookupService"]
