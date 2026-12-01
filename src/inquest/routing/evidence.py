"""Table evidence join. One seam where code nouns meet DB meta.

Code owns shape (tables, FK hubs, ops hits); the DB owns liveness
(counts, outcomes, trends) plus the failure ledger (stage, reason).
Consumers (rank, tools, prompt, scope) read this frozen map only —
never the snapshot or ledger directly. Join key is the casefold
qualified key, bare name as fallback, matching rank_key_tables and
activity_from_snapshot. Misses are explicit miss reasons, never
silent empties.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import LiveDataRead
from inquest.routing.signals import SnapshotRowReader
from inquest.runtime.db import StoredCatalog, TableFailure, TableOutcome

logger = get_logger(__name__)

EvidenceOutcome = Literal["ok", "guarded", "timeout", "skipped", "refused"]
"""Closed outcome vocabulary for the join. Trend words stay in trend."""

EvidenceStage = Literal[
    "",
    "structure",
    "partitions",
    "counts",
    "event-probe",
    "synonym-resolve",
    "grant-admit",
    "unknown",
]
"""Closed stage vocabulary. Empty means no failure recorded."""

EvidenceTrend = Literal["", "reload-suspected", "churn", "zeroed"]
"""Closed trend vocabulary. Empty means no trend."""

EvidenceMiss = Literal["", "no-snapshot", "not-in-snapshot", "no-count"]
"""Why a table is unscored. Empty means scored or explicitly excused."""


class TableEvidence(BaseModel):
    """One joined table. Frozen; every shared shape crosses the port frozen."""

    model_config = ConfigDict(frozen=True)

    qualified_key: str = Field(min_length=1, description="Casefold 'schema.name', or bare name.")
    row_count: int | None = Field(default=None, description="Live rows; None means unscored.")
    outcome: EvidenceOutcome = Field(default="ok", description="Capture outcome for this table.")
    stage: EvidenceStage = Field(default="", description="Ledger stage when failed.")
    trend: EvidenceTrend = Field(default="", description="Folded trend word when set.")
    reason: str = Field(default="", description="Short ledger reason, bounded.")
    miss_reason: EvidenceMiss = Field(default="", description="Why unscored, when unscored.")

    @property
    def scored(self) -> bool:
        """True when the table carries a count for ranking."""
        return self.row_count is not None


def _casefold_key(schema_name: str | None, table_name: str) -> str:
    """Join key: casefold qualified, bare when schema-less."""
    schema = (schema_name or "").casefold()
    name = table_name.casefold()
    return f"{schema}.{name}" if schema else name


def _fold_casefold(mapping: Mapping[str, object]) -> dict[str, object]:
    """Case-insensitive view of a snapshot map. First write wins."""
    folded: dict[str, object] = {}
    for key, value in mapping.items():
        folded.setdefault(key.casefold(), value)
    return folded


_OUTCOME_MAP: dict[str, EvidenceOutcome] = {
    "ok": "ok",
    "guarded": "guarded",
    "timeout": "timeout",
    "skipped": "skipped",
    "refused": "refused",
}
"""Capture outcomes only. Trend outcomes never land in outcome."""

_TREND_MAP: dict[str, EvidenceTrend] = {
    "reload-suspected": "reload-suspected",
    "churn": "churn",
    "zeroed": "zeroed",
}


def evidence_from_snapshot(
    snapshot: StoredCatalog,
    failures: tuple[TableFailure, ...] = (),
) -> dict[str, TableEvidence]:
    """Join one snapshot plus its ledger rows. Pure: same inputs, same map."""
    counts = _fold_casefold(snapshot.counts)
    outcomes = _fold_casefold(snapshot.outcomes)
    trends = _fold_casefold(snapshot.trend_outcomes)
    ledger: dict[str, TableFailure] = {}
    for row in failures:
        ledger.setdefault(row.qualified_key.casefold(), row)
    evidence: dict[str, TableEvidence] = {}
    for table in snapshot.tables:
        schema_name = table.schema_name
        table_name = table.table_ref.table_name
        key = _casefold_key(schema_name or None, table_name)
        raw_count = counts.get(key, counts.get(table_name.casefold()))
        row_count = int(raw_count) if isinstance(raw_count, int) else None
        raw_outcome = outcomes.get(key, outcomes.get(table_name.casefold()))
        outcome_value = raw_outcome.value if isinstance(raw_outcome, TableOutcome) else "ok"
        outcome: EvidenceOutcome = _OUTCOME_MAP.get(outcome_value, "guarded")
        raw_trend = trends.get(key, trends.get(table_name.casefold()))
        trend_value = raw_trend.value if isinstance(raw_trend, TableOutcome) else ""
        trend: EvidenceTrend = _TREND_MAP.get(trend_value, "")
        failure: TableFailure | None = ledger.get(key, ledger.get(table_name.casefold()))
        stage: EvidenceStage = ""
        reason = ""
        if failure is not None:
            if failure.stage.value == "structure":
                stage = "structure"
            elif failure.stage.value == "partitions":
                stage = "partitions"
            elif failure.stage.value == "counts":
                stage = "counts"
            elif failure.stage.value == "event-probe":
                stage = "event-probe"
            elif failure.stage.value == "synonym-resolve":
                stage = "synonym-resolve"
            elif failure.stage.value == "grant-admit":
                stage = "grant-admit"
            else:
                stage = "unknown"
            reason = failure.reason[:64]
            if outcome == "ok":
                outcome = _OUTCOME_MAP.get(failure.outcome.value, "guarded")
        if outcome == "skipped":
            miss: EvidenceMiss = ""
        elif row_count is None:
            miss = "no-count"
        else:
            miss = ""
        evidence[key] = TableEvidence(
            qualified_key=key,
            row_count=row_count,
            outcome=outcome,
            stage=stage,
            trend=trend,
            reason=reason,
            miss_reason=miss,
        )
    return evidence


def evidence_for_table(
    evidence: Mapping[str, TableEvidence],
    schema_name: str | None,
    table_name: str,
) -> TableEvidence | None:
    """Qualified, bare, then bare-suffix lookup. None means not in the snapshot.

    Bare owns nouns (the common inventory shape) match a qualified key by
    suffix; first sorted key wins so the result is deterministic.
    """
    key = _casefold_key(schema_name, table_name)
    found = evidence.get(key)
    if found is not None:
        return found
    bare = table_name.casefold()
    found = evidence.get(bare)
    if found is not None:
        return found
    suffix = f".{bare}"
    for candidate in sorted(evidence):
        if candidate.endswith(suffix):
            return evidence[candidate]
    return None


@runtime_checkable
class FailureLedgerReader(Protocol):
    """Unresolved ledger rows. Implemented by the runtime failure store."""

    async def unresolved_for(self, tenant_id: str, datasource_id: str) -> tuple[TableFailure, ...]:
        """Retry set, ordered by key."""
        ...


class TableEvidenceRead(BaseModel):
    """One evidence read. Rows plus separate snapshot/ledger availability.

    ``rows`` can be non-empty even when ``partial`` is true: a failed
    ledger read never erases usable snapshot-joined rows, it only marks the
    result as not fully resolved. Completeness is never inferred from
    ``bool(rows)`` — read ``snapshot.status`` and ``ledger.status`` instead.
    """

    model_config = ConfigDict(frozen=True)

    rows: dict[str, TableEvidence] = Field(default_factory=dict, description="Joined evidence.")
    snapshot: LiveDataRead = Field(description="Snapshot read outcome.")
    ledger: LiveDataRead = Field(description="Failure-ledger read outcome.")
    partial: bool = Field(
        default=False,
        description="Usable rows present but a contributing source failed or was skipped.",
    )


@runtime_checkable
class TableEvidencePort(Protocol):
    """Table evidence seam. Typed read per datasource, fail-open on fault."""

    async def evidence_for(self, tenant_id: str, datasource_id: str) -> TableEvidenceRead:
        """Return the joined read for one datasource. Never raises."""
        ...


class DbTableEvidenceReader:
    """Serve evidence from runtime-owned rows. Advisory only, never raises."""

    def __init__(
        self,
        snapshots: SnapshotRowReader,
        failures: FailureLedgerReader | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._failures = failures

    @traced("routing.evidence.fetch")
    @timed("routing.evidence.fetch")
    async def evidence_for(self, tenant_id: str, datasource_id: str) -> TableEvidenceRead:
        """Join one snapshot plus its ledger rows. Never raises; status never hides a fault."""
        logger.debug(
            "evidence requested tenant_id=%s datasource_id=%s",
            tenant_id,
            datasource_id,
        )
        try:
            snapshot = await self._snapshots.aget(tenant_id, datasource_id)
        except Exception:
            logger.exception(
                "evidence snapshot fault tenant_id=%s datasource_id=%s",
                tenant_id,
                datasource_id,
            )
            return TableEvidenceRead(
                rows={},
                snapshot=LiveDataRead(
                    status="unavailable", provenance="snapshot", detail="snapshot read fault"
                ),
                ledger=LiveDataRead(
                    status="unavailable", provenance="ledger", detail="not attempted"
                ),
                partial=False,
            )
        if snapshot is None:
            logger.info(
                "evidence answered tenant_id=%s datasource_id=%s tables=0 miss=no-snapshot",
                tenant_id,
                datasource_id,
            )
            return TableEvidenceRead(
                rows={},
                snapshot=LiveDataRead(
                    status="unavailable", provenance="snapshot", detail="no snapshot"
                ),
                ledger=LiveDataRead(
                    status="unavailable", provenance="ledger", detail="not attempted"
                ),
                partial=False,
            )
        snapshot_status = LiveDataRead(
            status="available_with_data" if snapshot.tables else "available_empty",
            provenance="snapshot",
        )
        failures: tuple[TableFailure, ...] = ()
        partial = False
        if self._failures is None:
            ledger_status = LiveDataRead(status="not_configured", provenance="ledger")
        else:
            try:
                failures = await self._failures.unresolved_for(tenant_id, datasource_id)
                ledger_status = LiveDataRead(
                    status="available_with_data" if failures else "available_empty",
                    provenance="ledger",
                )
            except Exception:
                logger.exception(
                    "evidence ledger fault tenant_id=%s datasource_id=%s",
                    tenant_id,
                    datasource_id,
                )
                ledger_status = LiveDataRead(
                    status="unavailable", provenance="ledger", detail="ledger read fault"
                )
                partial = True
        joined = evidence_from_snapshot(snapshot, failures)
        scored = sum(1 for item in joined.values() if item.scored)
        guarded = sum(1 for item in joined.values() if item.outcome == "guarded")
        refused = sum(1 for item in joined.values() if item.outcome == "refused")
        logger.info(
            "evidence answered tenant_id=%s datasource_id=%s "
            "tables=%d scored=%d guarded=%d refused=%d partial=%s",
            tenant_id,
            datasource_id,
            len(joined),
            scored,
            guarded,
            refused,
            partial,
        )
        return TableEvidenceRead(
            rows=joined, snapshot=snapshot_status, ledger=ledger_status, partial=partial
        )


__all__ = [
    "DbTableEvidenceReader",
    "EvidenceMiss",
    "EvidenceOutcome",
    "EvidenceStage",
    "EvidenceTrend",
    "FailureLedgerReader",
    "TableEvidence",
    "TableEvidencePort",
    "TableEvidenceRead",
    "evidence_for_table",
    "evidence_from_snapshot",
]
