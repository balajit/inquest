"""Table evidence merge tests. Join keys, closed vocab, advisory rank, bounded tools."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
from inquest.routing.evidence import (
    DbTableEvidenceReader,
    evidence_for_table,
    evidence_from_snapshot,
)
from inquest.routing.model import RepoEntry, RoutingReference, RoutingRequest
from inquest.routing.prompt import render_routing_prompt
from inquest.routing.rank import rank_services
from inquest.routing.tools import run_graph_tool
from inquest.runtime.db import (
    DatabaseDialect,
    FailureStage,
    StoredCatalog,
    TableFailure,
    TableOutcome,
)
from tests.doubles.catalog_ports import PresetSnapshots, ScriptedTableFailures


def _table(name: str, schema: str = "") -> TableSchema:
    return TableSchema(
        table_ref=TableRef(datasource_id="shop", schema_name=schema, table_name=name),
        columns=(ColumnSchema(name="id", data_type="TEXT"),),
    )


def _snapshot() -> StoredCatalog:
    now = datetime.now(UTC)
    return StoredCatalog(
        tenant_id="t",
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="fp-1",
        tables=(_table("orders", "billing"), _table("ghost", "billing")),
        counts={"billing.orders": 7},
        outcomes={"billing.ghost": TableOutcome.GUARDED},
        trend_outcomes={},
        reflected_at=now,
        checked_at=now,
    )


def _failures() -> tuple[TableFailure, ...]:
    return (
        TableFailure(
            tenant_id="t",
            datasource_id="shop",
            qualified_key="billing.ghost",
            stage=FailureStage.COUNTS,
            outcome=TableOutcome.GUARDED,
            first_run_id="run-1",
            last_run_id="run-2",
        ),
    )


def test_join_keys_and_closed_vocab() -> None:
    """Qualified keys casefold; outcomes/stages stay in the closed vocab."""
    joined = evidence_from_snapshot(_snapshot(), _failures())
    assert set(joined) == {"billing.orders", "billing.ghost"}
    orders = joined["billing.orders"]
    assert orders.row_count == 7
    assert orders.outcome == "ok"
    assert orders.miss_reason == ""
    ghost = joined["billing.ghost"]
    assert ghost.row_count is None
    assert ghost.outcome == "guarded"
    assert ghost.stage == "counts"
    assert ghost.miss_reason == "no-count"


def test_evidence_for_table_falls_back_to_bare() -> None:
    """Bare snapshot names resolve bare lookups; misses return None."""
    joined = evidence_from_snapshot(_snapshot())
    assert evidence_for_table(joined, "billing", "orders") is not None
    assert evidence_for_table(joined, None, "orders") is not None
    assert evidence_for_table(joined, "billing", "missing") is None


def test_rows_break_repo_ties_without_dropping() -> None:
    """Equal ref hits stay ordered by evidence rows; guarded keeps order with reason."""
    inventory = (
        RepoEntry(
            repo_root="shop/a-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("a",),
            owns=("orders",),
        ),
        RepoEntry(
            repo_root="shop/b-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("b",),
            owns=("orders",),
        ),
    )
    request = RoutingRequest(
        tenant_id="t",
        frame_id="frm_abc",
        kind="incident",
        references=(RoutingReference(kind="table", value="orders:1"),),
        query="checkout fails",
    )
    assert [h.repo_root for h in rank_services(request, inventory).hints] == [
        "shop/a-checkout",
        "shop/b-checkout",
    ]
    evidence = {
        "a": {"orders": _evidence_row("orders", None)},
        "b": {"orders": _evidence_row("orders", 9)},
    }
    ranked = rank_services(request, inventory, evidence)
    assert [h.repo_root for h in ranked.hints] == ["shop/b-checkout", "shop/a-checkout"]
    assert "meta:rows" in ranked.hints[0].reason


def _evidence_row(key: str, row_count: int | None):
    from inquest.routing.evidence import TableEvidence

    return TableEvidence(qualified_key=key, row_count=row_count)


def test_refused_deprioritizes_within_equal_standing() -> None:
    """Refusal never drops a grounded repo; it only loses the tie."""
    inventory = (
        RepoEntry(
            repo_root="shop/a-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("a",),
            owns=("orders",),
        ),
        RepoEntry(
            repo_root="shop/b-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("b",),
            owns=("orders",),
        ),
    )
    request = RoutingRequest(
        tenant_id="t",
        frame_id="frm_abc",
        kind="incident",
        references=(RoutingReference(kind="table", value="orders:1"),),
        query="checkout fails",
    )
    from inquest.routing.evidence import TableEvidence

    evidence = {
        "a": {"orders": TableEvidence(qualified_key="orders", row_count=3)},
        "b": {
            "orders": TableEvidence(
                qualified_key="orders", row_count=None, outcome="refused", stage="grant-admit"
            )
        },
    }
    ranked = rank_services(request, inventory, evidence)
    assert [h.repo_root for h in ranked.hints] == ["shop/a-checkout", "shop/b-checkout"]
    assert "meta:refused" in ranked.hints[1].reason


def test_tables_hot_enriched_and_bounded() -> None:
    """Evidence adds row_count/outcome/stage to hot rows only when present."""
    import json

    from inquest.code_intel.tables import TableActivity

    activity = {
        "shop": {
            "billing.orders": TableActivity(rate_per_day=5.0),
            "billing.ghost": TableActivity(rate_per_day=4.0),
        }
    }
    from inquest.routing.evidence import TableEvidence

    evidence = {
        "billing.orders": TableEvidence(qualified_key="billing.orders", row_count=7, outcome="ok"),
    }
    payload = json.loads(
        run_graph_tool(
            "tables.hot",
            json.dumps({"datasource_id": "shop"}),
            (),
            None,
            (),
            activity=activity,
            evidence={"shop": evidence},
        )
    )
    by_table = {row["table"]: row for row in payload["tables"]}
    assert by_table["billing.orders"]["row_count"] == 7
    assert by_table["billing.orders"]["outcome"] == "ok"
    assert "row_count" not in by_table["billing.ghost"]
    assert payload["total"] == 2


def test_prompt_meta_bounded_and_absent_without_evidence() -> None:
    """Meta appends counts only, never identifiers; absent without evidence."""
    entries = (
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("shop",),
            owns=("orders", "ghost"),
        ),
    )
    request = RoutingRequest(tenant_id="t", frame_id="f", query="q")
    _, plain = render_routing_prompt(request, entries)
    assert "meta=" not in plain.content
    from inquest.routing.evidence import TableEvidence

    evidence = {
        "shop": {
            "orders": TableEvidence(qualified_key="orders", row_count=7),
            "ghost": TableEvidence(qualified_key="ghost", outcome="guarded", stage="counts"),
        }
    }
    _, user = render_routing_prompt(request, entries, evidence)
    assert "meta=rows:1,guarded:1" in user.content
    assert "ghost" in user.content


def test_reader_distinguishes_no_snapshot_from_successful_empty() -> None:
    """CXT-02 #1/#3: no snapshot is not a successful empty read; empty rows are."""

    async def scenario() -> None:
        # No snapshot at all: distinct from a snapshot that exists and is empty.
        no_snapshot = await DbTableEvidenceReader(PresetSnapshots()).evidence_for("t", "ghost")
        assert no_snapshot.rows == {}
        assert no_snapshot.snapshot.status == "unavailable"
        assert no_snapshot.snapshot.detail == "no snapshot"
        assert no_snapshot.partial is False

        empty = StoredCatalog(
            tenant_id="t",
            datasource_id="empty-ds",
            dialect=DatabaseDialect.POSTGRESQL,
            fingerprint="fp-empty",
            tables=(),
            reflected_at=datetime.now(UTC),
            checked_at=datetime.now(UTC),
        )
        successful_empty = await DbTableEvidenceReader(PresetSnapshots(empty)).evidence_for(
            "t", "empty-ds"
        )
        assert successful_empty.rows == {}
        assert successful_empty.snapshot.status == "available_empty"
        assert successful_empty.partial is False

    asyncio.run(scenario())


def test_reader_snapshot_fault_reports_unavailable_never_false_success() -> None:
    """CXT-02 #2: a snapshot exception reports unavailable, never success."""

    class _BoomSnapshots:
        async def aget(self, tenant_id: str, datasource_id: str):  # type: ignore[no-untyped-def]
            raise RuntimeError("snapshot down")

    async def scenario() -> None:
        read = await DbTableEvidenceReader(_BoomSnapshots()).evidence_for("t", "shop")  # type: ignore[arg-type]
        assert read.rows == {}
        assert read.snapshot.status == "unavailable"
        assert read.partial is False

    asyncio.run(scenario())


def test_reader_ledger_fault_preserves_usable_rows_as_partial() -> None:
    """CXT-02 #4: usable snapshot rows survive a ledger fault, flagged partial."""

    class _BoomLedger:
        async def unresolved_for(self, tenant_id: str, datasource_id: str):  # type: ignore[no-untyped-def]
            raise RuntimeError("ledger down")

    async def scenario() -> None:
        read = await DbTableEvidenceReader(
            PresetSnapshots(_snapshot()),
            _BoomLedger(),  # type: ignore[arg-type]
        ).evidence_for("t", "shop")
        assert read.rows["billing.orders"].row_count == 7
        assert read.snapshot.status == "available_with_data"
        assert read.ledger.status == "unavailable"
        assert read.partial is True

    asyncio.run(scenario())


def test_reader_ledger_success_with_zero_failures_is_not_partial() -> None:
    """CXT-02 #5: a clean ledger read with zero failures is not partial."""

    async def scenario() -> None:
        read = await DbTableEvidenceReader(
            PresetSnapshots(_snapshot()), ScriptedTableFailures()
        ).evidence_for("t", "shop")
        assert read.rows["billing.orders"].row_count == 7
        assert read.ledger.status == "available_empty"
        assert read.partial is False

    asyncio.run(scenario())


def test_reader_happy_path_joins_snapshot_and_ledger_rows() -> None:
    """Full real-adapter happy path: both sources present with data."""

    async def scenario() -> None:
        reader = DbTableEvidenceReader(
            PresetSnapshots(_snapshot()), ScriptedTableFailures(*_failures())
        )
        read = await reader.evidence_for("t", "shop")
        assert read.rows["billing.orders"].row_count == 7
        assert read.snapshot.status == "available_with_data"
        assert read.ledger.status == "available_with_data"
        assert read.partial is False

    asyncio.run(scenario())


def test_reader_serialization_bounds_failure_detail() -> None:
    """CXT-02 #7: serialized reasons are bounded, never a raw exception payload."""

    class _BoomLedger:
        async def unresolved_for(self, tenant_id: str, datasource_id: str):  # type: ignore[no-untyped-def]
            raise RuntimeError("ledger down with a very very very long internal detail " * 10)

    async def scenario() -> None:
        read = await DbTableEvidenceReader(
            PresetSnapshots(_snapshot()),
            _BoomLedger(),  # type: ignore[arg-type]
        ).evidence_for("t", "shop")
        dumped = read.model_dump_json()
        assert "ledger down with a very" not in dumped
        assert len(read.ledger.detail) <= 128

    asyncio.run(scenario())
