"""Oracle sweep prerequisites: shapes, pure helpers, and guarded reflection.

Every test runs against fakes. Nothing here touches a live database.
"""

from __future__ import annotations

import time

import pytest

from inquest.code_intel.model import ForeignKeyRef
from inquest.runtime.db import (
    ORACLE_TEMPORAL_TYPES,
    POSTGRES_TEMPORAL_TYPES,
    DatabaseDialect,
    ReflectedColumn,
    ReflectedKind,
    ReflectedTable,
    StoredCatalog,
    TableOutcome,
    TablePartition,
    classify_event_time,
    find_missing_fk_targets,
    qualified_key,
    run_with_budget,
    select_recent_partitions,
)
from inquest.runtime.oracle.reflect import (
    SynonymTarget,
    _reflect_one,
    _resolve_synonyms,
    _try_call_timeout,
    count_exact_table,
    map_partition_rows,
    map_synonym_rows,
    probe_event_time_max,
)
from tests.doubles import ScriptedConnection, ScriptedInspector, ScriptedResult


def _columns(*specs: tuple[str, str]) -> tuple[ReflectedColumn, ...]:
    return tuple(ReflectedColumn(name=name, data_type=dtype) for name, dtype in specs)


def test_classify_event_time_needs_type_and_name() -> None:
    """Temporal type plus name hint wins in ordinal order."""
    columns = _columns(
        ("id", "NUMBER"),
        ("payload", "CLOB"),
        ("created_at", "TIMESTAMP(6)"),
        ("updated_on", "DATE"),
    )
    assert classify_event_time(columns, ORACLE_TEMPORAL_TYPES) == "created_at"
    assert classify_event_time(_columns(("id", "NUMBER")), ORACLE_TEMPORAL_TYPES) is None
    assert classify_event_time(_columns(("payload", "CLOB")), ORACLE_TEMPORAL_TYPES) is None
    assert (
        classify_event_time(_columns(("created_at", "VARCHAR2(32)")), ORACLE_TEMPORAL_TYPES) is None
    )
    assert (
        classify_event_time(_columns(("CREATED_AT", "date")), ORACLE_TEMPORAL_TYPES) == "CREATED_AT"
    )
    assert classify_event_time(_columns(("id", "TIMESTAMP")), POSTGRES_TEMPORAL_TYPES) is None


def test_select_recent_partitions_orders_and_bounds() -> None:
    """Newest positions first, bounded; position-less sorts last."""
    parts = (
        TablePartition(name="p_old", position=1, num_rows=10),
        TablePartition(name="p_new", position=3, num_rows=30),
        TablePartition(name="p_mid", position=2, num_rows=20),
        TablePartition(name="p_unknown", num_rows=5),
    )
    assert [p.name for p in select_recent_partitions(parts, 2)] == ["p_new", "p_mid"]
    assert [p.name for p in select_recent_partitions(parts, 10)][-1] == "p_unknown"


def test_missing_fk_targets_reports_dangling_only() -> None:
    """Same-schema and unique bare refs resolve; the rest is reported qualified."""
    catalog = [
        ReflectedTable(
            name="orders",
            schema_name="billing",
            foreign_keys=(
                ForeignKeyRef(columns=("c_id",), ref_table="customers", ref_columns=("id",)),
                ForeignKeyRef(columns=("a_id",), ref_table="archive.audit", ref_columns=("id",)),
                ForeignKeyRef(columns=("g_id",), ref_table="ghost", ref_columns=("id",)),
            ),
        ),
        ReflectedTable(name="customers", schema_name="billing"),
        ReflectedTable(name="orders", schema_name="archive"),
    ]
    assert find_missing_fk_targets(catalog) == ("archive.audit", "ghost")


def test_run_with_budget_returns_fast_and_times_out_slow() -> None:
    """Fast functions pass through; slow ones raise TimeoutError, never hang the test."""
    assert run_with_budget(lambda: 42, 5.0, label="t") == 42
    with pytest.raises(TimeoutError):
        run_with_budget(lambda: time.sleep(5), 0.05, label="t")
    with pytest.raises(ValueError):
        run_with_budget(lambda: 1, 0.0, label="t")


def test_qualified_key_forms() -> None:
    """Qualified when schema reported, bare otherwise."""
    assert qualified_key("billing", "orders") == "billing.orders"
    assert qualified_key(None, "events") == "events"
    assert qualified_key("", "events") == "events"


def test_map_synonym_rows_handles_remote_and_short_rows() -> None:
    """Remote links stay marked; ragged rows pad instead of raising."""
    (local, remote, short) = map_synonym_rows(
        [
            ("ORDERS", "BILLING", "ORDERS_BASE", None),
            ("REMOTE_T", "BILLING", "T", "DBLINK01"),
            ("LONELY",),
        ]
    )
    assert local == SynonymTarget(
        name="ORDERS", target_owner="BILLING", target_name="ORDERS_BASE", db_link=None
    )
    assert remote.db_link == "DBLINK01"
    assert short == SynonymTarget(name="LONELY", target_owner=None, target_name=None, db_link=None)


def test_map_partition_rows_full_and_slim() -> None:
    """Full rows keep HIGH_VALUE; slim rows leave it empty."""
    (full,) = map_partition_rows([("P202401", 1, 100, "TO_DATE('2024-02-01')")])
    assert full == TablePartition(
        name="P202401", position=1, num_rows=100, high_value="TO_DATE('2024-02-01')"
    )
    (slim,) = map_partition_rows([("P202402", 2, None)])
    assert slim.high_value is None and slim.num_rows is None
    assert map_partition_rows([]) == ()


def test_count_and_probe_helpers() -> None:
    """Exact counts and MAX probes return values; timeouts map to TIMEOUT."""
    assert count_exact_table(lambda: 41, 5.0) == (41, TableOutcome.OK)
    assert count_exact_table(lambda: time.sleep(5), 0.05) == (None, TableOutcome.TIMEOUT)
    assert probe_event_time_max(lambda: "2024-05-01", 5.0) == ("2024-05-01", TableOutcome.OK)
    assert probe_event_time_max(lambda: None, 5.0) == (None, TableOutcome.OK)
    assert probe_event_time_max(lambda: time.sleep(5), 0.05) == (None, TableOutcome.TIMEOUT)


def test_try_call_timeout_sets_and_restores() -> None:
    """The driver knob is set for the call and restored after."""
    conn = ScriptedConnection()
    assert conn.call_timeout is None
    restore = _try_call_timeout(conn, 3.0)
    assert conn.call_timeout == 3000
    restore()
    assert conn.call_timeout is None


def test_try_call_timeout_noop_without_knob() -> None:
    """Objects without a driver knob get a silent no-op."""

    class _Bare:
        pass

    restore = _try_call_timeout(_Bare(), 3.0)  # type: ignore[arg-type]
    restore()


def _inspector() -> ScriptedInspector:
    return ScriptedInspector(
        schemas=["BILLING"],
        tables={"BILLING": ["ORDERS"]},
        views={"BILLING": ["ORDER_V"]},
        columns={
            ("BILLING", "ORDERS"): [
                {"name": "ID", "type": "NUMBER", "nullable": False},
                {"name": "PLACED_AT", "type": "TIMESTAMP(6)", "nullable": True},
                {"name": "NOTE", "type": "LONG", "nullable": True},
            ],
            ("BILLING", "ORDER_V"): [
                {"name": "ID", "type": "NUMBER", "nullable": True},
            ],
        },
        pk={("BILLING", "ORDERS"): ["ID"]},
        fks={},
    )


def test_reflect_one_table_counts_and_probes() -> None:
    """A table gets columns, PK, event time, count, and probe with OK outcome."""
    conn = ScriptedConnection(
        [
            ("ALL_TAB_PARTITIONS", ScriptedResult([])),
            ("COUNT(*)", ScriptedResult([], value=41)),
            ("MAX(", ScriptedResult([], value="2024-05-01")),
        ]
    )
    table, counts_open = _reflect_one(
        conn,  # type: ignore[arg-type]
        _inspector(),
        "BILLING",
        "ORDERS",
        ReflectedKind.TABLE,
        None,
        5.0,
        True,
        None,
        8,
    )
    assert table is not None
    assert table.kind is ReflectedKind.TABLE
    assert [c.name for c in table.columns] == ["ID", "PLACED_AT", "NOTE"]
    assert table.columns[2].data_type == "TEXT"
    assert table.primary_key == ("ID",)
    assert table.event_time_column == "PLACED_AT"
    assert table.row_count == 41
    assert table.event_time_max == "2024-05-01"
    assert table.outcome is TableOutcome.OK
    assert counts_open is True


def test_reflect_one_view_guards_pk_and_skips_counts() -> None:
    """Views keep columns; PK/FK attempts guard to empty; counts skip."""
    inspector = ScriptedInspector(
        schemas=["BILLING"],
        views={"BILLING": ["ORDER_V"]},
        columns={("BILLING", "ORDER_V"): [{"name": "ID", "type": "NUMBER"}]},
        fail_on=("pk", "fks"),
    )
    table, _ = _reflect_one(
        ScriptedConnection(),  # type: ignore[arg-type]
        inspector,
        "BILLING",
        "ORDER_V",
        ReflectedKind.VIEW,
        None,
        5.0,
        True,
        None,
        8,
    )
    assert table is not None
    assert table.primary_key == ()
    assert table.outcome is TableOutcome.SKIPPED
    assert table.row_count is None


def test_reflect_one_synonym_node_keeps_target() -> None:
    """Synonyms become nodes with a qualified refers_to, no columns read."""
    target = SynonymTarget(name="O", target_owner="BILLING", target_name="ORDERS_BASE")
    table, _ = _reflect_one(
        ScriptedConnection(),  # type: ignore[arg-type]
        _inspector(),
        "BILLING",
        "O",
        ReflectedKind.SYNONYM,
        target,
        None,
        True,
        None,
        8,
    )
    assert table is not None
    assert table.refers_to == "BILLING.ORDERS_BASE"
    assert table.outcome is TableOutcome.OK


def test_resolve_synonyms_marks_unresolved_guarded() -> None:
    """Remote or dangling synonym bases stay visible but guarded."""
    tables = [
        ReflectedTable(name="ORDERS_BASE", schema_name="BILLING"),
        ReflectedTable(
            name="O_OK",
            schema_name="BILLING",
            kind=ReflectedKind.SYNONYM,
            refers_to="BILLING.ORDERS_BASE",
        ),
        ReflectedTable(
            name="O_DANGLE",
            schema_name="BILLING",
            kind=ReflectedKind.SYNONYM,
            refers_to="BILLING.GONE",
        ),
        ReflectedTable(name="O_REMOTE", schema_name="BILLING", kind=ReflectedKind.SYNONYM),
    ]
    _resolve_synonyms(tables)
    assert tables[1].outcome is TableOutcome.OK
    assert tables[2].outcome is TableOutcome.GUARDED
    assert tables[3].outcome is TableOutcome.GUARDED


def _stored_snapshot_for_fold() -> StoredCatalog:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.ORACLE,
        fingerprint="fp-1",
        tables=(),
        counts={},
        counts_at=None,
        outcomes={"billing.orders": TableOutcome.GUARDED},
        trend_outcomes={},
        windows={},
        missing_fk_targets=(),
        reflected_at=now,
        checked_at=now,
    )


def test_fold_signals_unchanged_returns_none_when_idle() -> None:
    """Identical signal maps mean no write; the atouch already stamped the read."""
    from inquest.runtime.db import _fold_signals_onto_unchanged

    stored = _stored_snapshot_for_fold()
    assert (
        _fold_signals_onto_unchanged(
            stored,
            counts=dict(stored.counts),
            counts_at=stored.counts_at,
            outcomes=dict(stored.outcomes),
            trends=dict(stored.trend_outcomes),
            windows=dict(stored.windows),
            missing_fk_targets=tuple(stored.missing_fk_targets),
            now=stored.checked_at,
        )
        is None
    )


def test_fold_signals_unchanged_advances_counts_and_clears_outcomes() -> None:
    """Fresh counts land and resolved guards clear while structure never moves."""
    from datetime import UTC, datetime

    from inquest.runtime.db import _fold_signals_onto_unchanged

    stored = _stored_snapshot_for_fold()
    now = datetime.now(UTC)
    updated = _fold_signals_onto_unchanged(
        stored,
        counts={"billing.orders": 7},
        counts_at=now,
        outcomes={},
        trends={},
        windows=dict(stored.windows),
        missing_fk_targets=(),
        now=now,
    )
    assert updated is not None
    assert updated.counts == {"billing.orders": 7}
    assert updated.counts_at == now
    assert updated.outcomes == {}
    assert updated.fingerprint == stored.fingerprint
    assert updated.reflected_at == stored.reflected_at
    assert updated.tables == stored.tables
    assert updated.checked_at == now
