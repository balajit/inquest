"""Shared liveness derivation over stored catalog signals.

One implementation for both planes: the operator path (key-tables report) and
the investigation path (rank reasons, hot tools, consult ordering) resolve the
same folded windows through these functions, so the two can never disagree.
Pure functions only — stores stay with the callers.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from inquest.code_intel.tables import TableActivity
from inquest.foundation.logging import get_logger
from inquest.runtime.db import StoredCatalog, TableOutcome

logger = get_logger(__name__)

HOT_MIN_RATE_PER_DAY = 1.0
"""A datasource is hot when its fastest table writes at least a row a day.

Tie-break magnitude only: consult order already leads with verified, and the
rank term carries the continuous rate. The floor keeps idle-but-sampled
datasources out of the hot set instead of rewarding mere measurability.
"""

_MAX_HOT_TABLES = 20
"""Per-datasource hot-table cap. Bounded prompts, never full estate dumps."""


@runtime_checkable
class SignalsPublisher(Protocol):
    """Live liveness stamps. Advisory: a missed stamp heals on the next tick."""

    async def amark_verified(
        self, tenant_id: str, datasource_id: str, verified: bool, at: datetime
    ) -> None:
        """Upsert one signal. The verify flag stays the source of truth."""
        ...

    async def alist_sources(self, tenant_id: str) -> tuple[str, ...]:
        """Every datasource_id with a signals row for one tenant."""
        ...

    async def adelete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one signal. False when absent; idempotent."""
        ...


def activity_from_snapshot(snapshot: StoredCatalog) -> dict[str, TableActivity]:
    """Resolve folded windows into ranking signals, keyed casefolded-qualified.

    Rate takes the first known window (daily, weekly, hourly, monthly); the
    trend word rides through verbatim for reason rendering. Ranking consumes
    both maps as distinct evidence per the agentic split.
    """
    activity: dict[str, TableActivity] = {}
    for key, fold in snapshot.windows.items():
        rate = fold.v_24h
        if rate is None:
            rate = fold.v_7d
        if rate is None:
            rate = fold.v_1h
        if rate is None:
            rate = fold.v_30d
        trend = snapshot.trend_outcomes.get(key)
        trend_word: Literal["", "reload-suspected", "churn", "zeroed"] = ""
        if trend is TableOutcome.RELOAD_SUSPECTED:
            trend_word = "reload-suspected"
        elif trend is TableOutcome.CHURN:
            trend_word = "churn"
        elif trend is TableOutcome.ZEROED:
            trend_word = "zeroed"
        activity[key.casefold()] = TableActivity(
            rate_per_day=rate,
            last_write=fold.last_ts,
            trend=trend_word,
        )
    logger.debug(
        "signal activity resolved tables=%d",
        len(activity),
    )
    return activity


def is_hot(activity: dict[str, TableActivity]) -> bool:
    """One datasource hot when its fastest table clears the floor."""
    return any((signal.rate_per_day or 0.0) >= HOT_MIN_RATE_PER_DAY for signal in activity.values())


def hot_tables(
    activity: dict[str, TableActivity], limit: int = _MAX_HOT_TABLES
) -> dict[str, object]:
    """Hottest tables first, bounded with an explicit truncation flag."""
    ranked = sorted(
        activity.items(),
        key=lambda item: (-(item[1].rate_per_day or 0.0), item[0]),
    )
    rows = [
        {
            "table": key,
            "rate_per_day": signal.rate_per_day,
            "trend": signal.trend,
        }
        for key, signal in ranked
        if (signal.rate_per_day or 0.0) > 0
    ]
    capped = rows[: max(1, limit)]
    return {"tables": capped, "truncated": len(rows) > len(capped), "total": len(rows)}


__all__ = [
    "HOT_MIN_RATE_PER_DAY",
    "SignalsPublisher",
    "activity_from_snapshot",
    "hot_tables",
    "is_hot",
]
