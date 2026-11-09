"""Key-table ranking tests: hub shape plus owns seed plus row dampening."""

from __future__ import annotations

from inquest.code_intel import (
    content_key_for,
    parse_ddl,
    rank_key_tables,
)
from inquest.code_intel.model import (
    DbOperation,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
    TableRef,
)

_SCHEMA = """
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    status TEXT
);
CREATE TABLE order_line (
    order_id INTEGER NOT NULL REFERENCES orders (order_id),
    sku TEXT NOT NULL,
    PRIMARY KEY (order_id, sku)
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY
);
CREATE TABLE line_tag (
    order_id INTEGER NOT NULL REFERENCES order_line (order_id),
    audit_id INTEGER NOT NULL REFERENCES audit_log (id),
    PRIMARY KEY (order_id, audit_id)
);
"""


def _operations(names: list[str]) -> list[DbOperationRef]:
    scope = RevisionScope(repo_ref="shop", revision="rev-1")
    symbol = SymbolRef(
        scope=scope,
        qualified_name="shop.OrderDao#count",
        content_key=content_key_for("count"),
    )
    return [
        DbOperationRef(
            symbol_ref=symbol,
            table_ref=TableRef(datasource_id="shop", table_name=name),
            operation=DbOperation.SELECT,
            confidence=OutcomeStatus.RESOLVED,
        )
        for name in names
    ]


def test_owns_seed_and_calls_order_the_board() -> None:
    """Owned plus called tables outrank untouched ones, with reasons attached."""
    tables = parse_ddl(_SCHEMA)
    ranked = rank_key_tables(
        tables, _operations(["orders", "orders", "order_line"]), owns=("orders",)
    )
    assert [entry.table.table_name for entry in ranked] == [
        "orders",
        "order_line",
        "audit_log",
        "line_tag",
    ]
    top = ranked[0]
    assert "owns" in top.reasons
    assert "call:2" in top.reasons
    assert "hub:1" in top.reasons


def test_link_tables_score_half() -> None:
    """Junction-shaped tables halve even when called."""
    tables = parse_ddl(_SCHEMA)
    ranked = rank_key_tables(tables, _operations(["line_tag", "audit_log"]))
    by_name = {entry.table.table_name: entry for entry in ranked}
    assert by_name["line_tag"].score < by_name["audit_log"].score
    assert "link-table" in by_name["line_tag"].reasons


def test_zero_row_tables_drop_but_stay_listed() -> None:
    """Empty tables lose half their score and keep their reference."""
    tables = parse_ddl(_SCHEMA)
    ranked = rank_key_tables(
        tables,
        _operations(["orders", "audit_log"]),
        row_counts={"orders": 41, "order_line": 0, "audit_log": 7},
    )
    by_name = {entry.table.table_name: entry for entry in ranked}
    assert "zero-rows" in by_name["order_line"].reasons
    assert "zero-rows" not in by_name["audit_log"].reasons
    assert set(by_name) == {"orders", "order_line", "audit_log", "line_tag"}


def test_qualified_owns_and_counts_stay_schema_scoped() -> None:
    """Qualified owns and counts fire only on their schema's table."""
    tables = parse_ddl(
        "CREATE TABLE billing.orders (id INT); CREATE TABLE archive.orders (id INT);",
        "shop",
    )
    ranked = rank_key_tables(
        tables,
        [],
        owns=("billing.orders",),
        row_counts={"archive.orders": 0},
    )
    by_schema = {(e.table.schema_name, e.table.table_name): e for e in ranked}
    assert "owns" in by_schema[("billing", "orders")].reasons
    assert "owns" not in by_schema[("archive", "orders")].reasons
    assert "zero-rows" in by_schema[("archive", "orders")].reasons
    assert "zero-rows" not in by_schema[("billing", "orders")].reasons


def test_ranking_is_deterministic() -> None:
    """Same inputs twice yield byte-equal ranks."""
    tables = parse_ddl(_SCHEMA)
    first = rank_key_tables(tables, _operations(["orders"]), owns=("orders",))
    second = rank_key_tables(tables, _operations(["orders"]), owns=("orders",))
    assert first == second


def test_velocity_promotes_hot_table_with_reasons() -> None:
    """A hot writer outranks a cold structural peer; the rate shows in reasons."""
    from datetime import UTC, datetime

    from inquest.code_intel import TableActivity

    tables = parse_ddl(_SCHEMA)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    ranked = rank_key_tables(
        tables,
        [],
        activity={
            "audit_log": TableActivity(rate_per_day=1200.0, last_write=now),
        },
        at=now,
    )
    by_name = {entry.table.table_name: entry for entry in ranked}
    assert by_name["audit_log"].score > by_name["orders"].score
    assert "write:+1.2k/d" in by_name["audit_log"].reasons
    assert "written:0m-ago" in by_name["audit_log"].reasons
    assert "write:" not in " ".join(by_name["orders"].reasons)


def test_velocity_bonus_is_capped_at_owns_magnitude() -> None:
    """No estate size lets hotness dethrone an owned structural hub."""
    from datetime import UTC, datetime

    from inquest.code_intel import TableActivity

    tables = parse_ddl(_SCHEMA)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    ranked = rank_key_tables(
        tables,
        _operations(["orders", "orders"]),
        owns=("orders",),
        activity={
            "audit_log": TableActivity(rate_per_day=1e9, last_write=now),
            "orders": TableActivity(rate_per_day=1.0, last_write=now),
        },
        at=now,
    )
    by_name = {entry.table.table_name: entry for entry in ranked}
    hot = by_name["audit_log"]
    hub = by_name["orders"]
    # audit_log static score is 1 (one inbound edge); the activity bonus
    # never exceeds the owns-seed magnitude even at a billion rows/day.
    assert hot.score <= 1.0 + 2.0
    assert hub.score > hot.score


def test_trend_words_surface_without_adding_credit() -> None:
    """Reload, churn, and zeroed explain; only positive velocity pays."""
    from datetime import UTC, datetime

    from inquest.code_intel import TableActivity

    tables = parse_ddl(_SCHEMA)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    ranked = rank_key_tables(
        tables,
        [],
        activity={
            "orders": TableActivity(rate_per_day=None, last_write=now, trend="reload-suspected"),
            "audit_log": TableActivity(rate_per_day=-5.0, last_write=now, trend="churn"),
            "order_line": TableActivity(rate_per_day=None, last_write=now, trend="zeroed"),
        },
        at=now,
    )
    by_name = {entry.table.table_name: entry for entry in ranked}
    assert "reload-suspected" in by_name["orders"].reasons
    assert "churn" in by_name["audit_log"].reasons
    assert "zeroed" in by_name["order_line"].reasons
    assert not any(reason.startswith("write:") for reason in by_name["orders"].reasons)
    assert not any(reason.startswith("write:") for reason in by_name["audit_log"].reasons)


def test_unknown_velocity_adds_no_term() -> None:
    """Tables without samples rank exactly as before, reasons untouched."""
    tables = parse_ddl(_SCHEMA)
    plain = rank_key_tables(tables, _operations(["orders"]))
    with_activity = rank_key_tables(tables, _operations(["orders"]), activity={}, at=None)
    assert plain == with_activity
