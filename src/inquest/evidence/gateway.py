"""Evidence gateway port. One pull, many families, grants enforced per row."""

from __future__ import annotations

from inquest.evidence.config import EvidenceGatewayConfig
from inquest.evidence.model import (
    CompletenessKind,
    EvidenceGatewayPort,
    EvidenceRequest,
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    FamilyCompleteness,
    LimitationCode,
    MissedSource,
    MissReasonCode,
)
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.grants import GrantPort, GrantReason

logger = get_logger(__name__)


def _matches(row: EvidenceRow, query: str) -> bool:
    """Substring match over ref and snippet. Empty query matches everything."""
    terms = query.lower().split()
    if not terms:
        return True
    haystack = f"{row.ref} {row.snippet}".lower()
    return all(term in haystack for term in terms)


def _rank_key(row: EvidenceRow) -> tuple[bool, float, str]:
    """Scored first by descending score, unscored last, ref ascending for determinism."""
    return (
        row.score is None,
        -(row.score if row.score is not None else 0.0),
        row.ref,
    )


def _consult_order(
    requested: tuple[EvidenceSource, ...] | None,
) -> tuple[EvidenceSource, ...]:
    """Requested order wins; default consults code, table, catalog, config, log, then row."""
    if requested is None:
        return (
            EvidenceSource.CODE,
            EvidenceSource.TABLE,
            EvidenceSource.CATALOG,
            EvidenceSource.CONFIG,
            EvidenceSource.LOG,
            EvidenceSource.ROW,
        )
    return tuple(dict.fromkeys(requested))


class InMemoryEvidenceGateway:
    """Gateway port over preloaded rows. Deterministic; no I/O.

    Grant mapping is a Wave C placeholder: every row is checked as
    ("evidence.read", row.datasource_id, row.ref). Real adapters will map
    per-provider capabilities when they wire in.
    """

    def __init__(
        self,
        grants: GrantPort,
        config: EvidenceGatewayConfig | None = None,
        rows: tuple[EvidenceRow, ...] | None = None,
    ) -> None:
        self._grants = grants
        self._config = config or EvidenceGatewayConfig()
        self._rows = list(rows) if rows is not None else []

    def preload(self, row: EvidenceRow) -> None:
        """Stage one row. Test and consumer seeding only."""
        self._rows.append(row)

    @traced("evidence.retrieve")
    @timed("evidence.retrieve")
    async def retrieve(self, request: EvidenceRequest) -> EvidenceResult:
        """Filter by tenant, family, datasource, and text; score-ranked with ceilings.

        scope_hints do not apply here: preloaded rows carry no fan-out cost to order.
        """
        logger.debug(
            "evidence request received tenant_id=%s sources=%s query_chars=%d limit=%d",
            request.tenant_id,
            ",".join(sorted(s.value for s in request.sources))
            if request.sources is not None
            else "default",
            len(request.query),
            request.limit,
        )
        wanted = (
            set(request.sources)
            if request.sources is not None
            else {
                EvidenceSource.CODE,
                EvidenceSource.TABLE,
                EvidenceSource.CATALOG,
                EvidenceSource.CONFIG,
                EvidenceSource.LOG,
                EvidenceSource.ROW,
            }
        )
        kept: list[EvidenceRow] = []
        misses: list[MissedSource] = []
        ungranted: list[str] = []
        for source in _consult_order(request.sources):
            if source not in wanted:
                continue
            scoped = [
                row
                for row in self._rows
                if row.tenant_id == request.tenant_id and row.source is source
            ]
            if request.datasource_ids is not None:
                wanted_ids = set(request.datasource_ids)
                scoped = [row for row in scoped if row.datasource_id in wanted_ids]
            matched = [row for row in scoped if _matches(row, request.query)]
            allowed: list[EvidenceRow] = []
            refused_datasource = ""
            refused_reason = ""
            for row in matched:
                verdict = self._grants.check(
                    request.tenant_id, "evidence.read", row.datasource_id, row.ref
                )
                if verdict.allow:
                    allowed.append(row)
                else:
                    if not refused_reason:
                        refused_datasource = row.datasource_id
                        refused_reason = verdict.reason.value
                    ungranted.append(f"{row.datasource_id}:{row.ref}")
            if not matched:
                misses.append(
                    MissedSource(source=source, reason=MissReasonCode.EMPTY, datasource_id="")
                )
            elif not allowed:
                misses.append(
                    MissedSource(
                        source=source,
                        reason=MissReasonCode.UNGRANTED,
                        grant_reason=GrantReason(refused_reason),
                        datasource_id=refused_datasource,
                    )
                )
            kept.extend(allowed)
        kept.sort(key=_rank_key)
        size = min(request.limit, self._config.max_limit)
        collected_total = len(kept)
        truncated = collected_total > size or size != request.limit
        page = kept[:size] if size else []
        if ungranted:
            logger.warning(
                "evidence rows refused names=%s",
                bounded(ungranted),
            )
        logger.info(
            "evidence retrieved tenant_id=%s rows=%d misses=%d truncated=%s",
            request.tenant_id,
            len(page),
            len(misses),
            truncated,
        )
        return EvidenceResult(
            entries=tuple(page),
            collected_total=collected_total,
            truncated=truncated,
            limitation_code=LimitationCode.TRUNCATED if truncated else None,
            completeness=tuple(
                FamilyCompleteness(
                    source=source,
                    collected=sum(1 for row in kept if row.source is source),
                    kind=CompletenessKind.EXACT,
                    has_more=False,
                )
                for source in _consult_order(request.sources)
            ),
            misses=tuple(misses),
        )


__all__ = ["EvidenceGatewayPort", "InMemoryEvidenceGateway"]
