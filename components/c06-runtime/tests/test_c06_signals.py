"""Shared liveness derivation goldens: one implementation, both planes."""

from __future__ import annotations

from datetime import UTC, datetime

from inquest.code_intel.tables import TableActivity
from inquest.runtime.db import StoredCatalog, TableOutcome, TableWindowFold
from inquest.runtime.signals import (
    HOT_MIN_RATE_PER_DAY,
    activity_from_snapshot,
    hot_tables,
    is_hot,
)


def _snapshot(**overrides: object) -> StoredCatalog:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": "oracle",
        "fingerprint": "fp",
        "tables": (),
        "counts": {},
        "counts_at": None,
        "outcomes": {},
        "trend_outcomes": {},
        "missing_fk_targets": (),
        "windows": {},
        "reflected_at": now,
        "checked_at": now,
    }
    fields.update(overrides)
    return StoredCatalog(**fields)  # type: ignore[arg-type]


def _fold(**overrides: object) -> TableWindowFold:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "last_count": 10,
        "last_ts": now,
        "v_1h": None,
        "v_24h": None,
        "v_7d": None,
        "v_30d": None,
    }
    fields.update(overrides)
    return TableWindowFold(**fields)  # type: ignore[arg-type]


def test_activity_prefers_daily_then_weekly_rate() -> None:
    """Rate resolution order is daily, weekly, hourly, monthly."""
    snapshot = _snapshot(
        windows={
            "billing.orders": _fold(v_24h=12.0, v_7d=7.0, v_1h=1.0, v_30d=30.0),
            "billing.audit": _fold(v_7d=7.0, v_1h=1.0, v_30d=30.0),
            "billing.ledger": _fold(v_1h=1.0, v_30d=30.0),
            "billing.archive": _fold(v_30d=30.0),
            "billing.quiet": _fold(),
        }
    )
    activity = activity_from_snapshot(snapshot)
    assert activity["billing.orders"].rate_per_day == 12.0
    assert activity["billing.audit"].rate_per_day == 7.0
    assert activity["billing.ledger"].rate_per_day == 1.0
    assert activity["billing.archive"].rate_per_day == 30.0
    assert activity["billing.quiet"].rate_per_day is None


def test_activity_keys_casefold_and_carry_trends() -> None:
    """Keys fold case; trend words ride through verbatim."""
    snapshot = _snapshot(
        windows={"BILLING.Orders": _fold(v_24h=5.0)},
        trend_outcomes={"BILLING.Orders": TableOutcome.RELOAD_SUSPECTED},
    )
    activity = activity_from_snapshot(snapshot)
    assert set(activity) == {"billing.orders"}
    assert activity["billing.orders"].trend == "reload-suspected"
    assert activity["billing.orders"].last_write is not None


def test_activity_unknown_trend_reads_empty() -> None:
    """Guarded/timed outcomes are not trends; the word stays empty."""
    snapshot = _snapshot(
        windows={"billing.orders": _fold(v_24h=5.0)},
        trend_outcomes={"billing.orders": TableOutcome.GUARDED},
    )
    assert activity_from_snapshot(snapshot)["billing.orders"].trend == ""


def _activity(**rates: float | None) -> dict[str, TableActivity]:
    """TableActivity rows keyed qualified, mirroring the shared resolution."""
    return {
        key: TableActivity(rate_per_day=rate, last_write=None, trend="")
        for key, rate in rates.items()
    }


def test_is_hot_needs_a_table_over_the_floor() -> None:
    """A datasource is hot when its fastest table clears the daily floor."""
    assert is_hot({}) is False
    assert is_hot(_activity(**{"billing.quiet": None})) is False
    assert is_hot(_activity(**{"billing.trickle": HOT_MIN_RATE_PER_DAY - 0.5})) is False
    assert is_hot(_activity(**{"billing.writer": HOT_MIN_RATE_PER_DAY})) is True


def test_hot_tables_bound_with_explicit_truncation() -> None:
    """Hottest first, capped, and the truncation flag tells the truth."""
    activity = _activity(**{f"billing.t{i:02d}": float(100 - i) for i in range(25)})
    payload = hot_tables(activity)
    assert payload["total"] == 25
    assert payload["truncated"] is True
    assert [row["table"] for row in payload["tables"]] == [f"billing.t{i:02d}" for i in range(20)]
    assert payload["tables"][0]["rate_per_day"] == 100.0
    small = hot_tables(_activity(**{"billing.one": 3.0}))
    assert small == {
        "tables": [{"table": "billing.one", "rate_per_day": 3.0, "trend": ""}],
        "truncated": False,
        "total": 1,
    }


def test_hot_tables_skip_unmeasured() -> None:
    """Never-sampled tables are unknown velocity, never hot rows."""
    assert hot_tables(_activity(**{"billing.quiet": None})) == {
        "tables": [],
        "truncated": False,
        "total": 0,
    }
