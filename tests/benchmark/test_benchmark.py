"""Benchmark self-test. Synthetic estate in tmp; determinism, equality, DB deltas."""

from __future__ import annotations

import json
from pathlib import Path

from tests.benchmark.model import BenchQuestion
from tests.benchmark.questions import (
    example_inventory,
    example_questions,
    load_inventory,
    load_questions,
    select_questions,
)
from tests.benchmark.report import write_report, write_reverdict
from tests.benchmark.runner import build_corpus, run_benchmark
from tests.benchmark.trace import analyze_trace, diff_traces, normalize_trace


def _estate(root: Path) -> None:
    (root / "shop" / "checkout").mkdir(parents=True)
    (root / "shop" / "checkout" / "Shop.java").write_text(
        "class CheckoutOrders {\n  void checkout(String orders) {}\n}\n", encoding="utf-8"
    )
    (root / "shop" / "pricing").mkdir(parents=True)
    (root / "shop" / "pricing" / "Pricing.java").write_text(
        "class PriceRule {\n  void priceRule(String rule) {}\n}\n", encoding="utf-8"
    )


def test_self_test_end_to_end() -> None:
    """Example set runs green twice identical, with DB deltas and traceable verdicts."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        estate = Path(tmp) / "estate"
        _estate(estate)
        inventory = example_inventory()
        corpus, per_repo = build_corpus(estate, inventory)
        assert per_repo == {"shop/checkout": 1, "shop/pricing": 1}
        out: dict[str, object] = run_benchmark(
            example_questions(), inventory, estate, corpus, runs=2
        )
        summary = out["summary"]
        assert isinstance(summary, dict)
        assert summary["failed"] == 0
        assert summary["passed"] == 3
        assert summary["skipped"] == 0
        assert summary["hint_hit_rate"] == 1.0
        traces = out["traces"]
        assert isinstance(traces, list) and len(traces) == 3
        first = traces[0]
        assert isinstance(first, dict)
        db = first["db"]
        assert isinstance(db, dict)
        before = db["before"]
        after = db["after"]
        assert isinstance(before, dict) and isinstance(after, dict)
        assert after["turn"] >= before["turn"] + 1
        assert after["memory"] >= before["memory"] + 1
        verdict = analyze_trace(first)
        assert verdict.passed is True
        again = run_benchmark(example_questions(), inventory, estate, corpus, runs=1)
        other = again["traces"]
        assert isinstance(other, list)
        assert isinstance(other[0], dict)
        assert diff_traces(normalize_trace(first), normalize_trace(other[0])) == {"differing": []}
        report_path = write_report(out, Path(tmp) / "out")
        assert report_path.exists()
        assert (Path(tmp) / "out" / "trend.jsonl").exists()
        reverdict = write_reverdict(report_path, verdict.model_dump(mode="json"), Path(tmp) / "out")
        assert reverdict.exists()


def test_out_of_corpus_questions_skip() -> None:
    """Expected services outside the inventory skip with a reason, never fail."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        estate = Path(tmp) / "estate"
        _estate(estate)
        inventory = example_inventory()
        corpus, _ = build_corpus(estate, inventory)
        questions = [
            BenchQuestion(
                id="Q9",
                band="fuzzy",
                query="missing service",
                expected_services_top_k=("ghost",),
            )
        ]
        out: dict[str, object] = run_benchmark(questions, inventory, estate, corpus, runs=1)
        assert out["summary"]["total"] == 1
        assert out["summary"]["passed"] == 0
        assert out["summary"]["failed"] == 0
        assert out["summary"]["skipped"] == 1
        assert out["summary"]["pending_evidence"] == 0
        assert out["summary"]["hint_hit_rate"] is None
        assert out["summary"]["total_ms"] >= 0
        assert out["skipped"] == [{"id": "Q9", "reason": "out-of-corpus"}]


def test_llm_router_wires_through_harness() -> None:
    """Scripted judge answers through the full harness; traces record the engine."""
    import tempfile

    from tests.doubles import ScriptedLlmCompletion

    with tempfile.TemporaryDirectory() as tmp:
        estate = Path(tmp) / "estate"
        _estate(estate)
        inventory = example_inventory()
        corpus, _ = build_corpus(estate, inventory)
        llm = ScriptedLlmCompletion('[{"repo_root": "shop/checkout", "reason": "owns orders"}]')
        out: dict[str, object] = run_benchmark(
            example_questions(), inventory, estate, corpus, runs=1, router_llm=llm
        )
        assert len(llm.calls) == 3
        traces = out["traces"]
        assert isinstance(traces, list) and len(traces) == 3
        for trace in traces:
            assert isinstance(trace, dict)
            routing = trace["routing"]
            assert isinstance(routing, dict)
            assert routing["strategy"] == "llm"
            assert routing["hints"] == [
                {"datasource_id": "shop", "rank": 1, "reason": "owns orders"}
            ]
            assert routing["inventory_digest"] != ""
            control = routing["control"]
            assert isinstance(control, dict)
            assert control["strategy"] == "deterministic"
            assert control["inventory_digest"] == routing["inventory_digest"]
            environment = trace["environment"]
            assert isinstance(environment, dict)
            assert environment["router"] == "llm"
        verdicts = out["verdicts"]
        assert isinstance(verdicts, list)
        first = next(v for v in verdicts if isinstance(v, dict) and v.get("question_id") == "E01")
        assert isinstance(first, dict)
        checks = first["checks"]
        assert isinstance(checks, dict)
        assert checks["top_k_hit"] is True


def test_goldens_load() -> None:
    """Committed example goldens parse and select correctly."""
    root = Path(__file__).parent / "goldens" / "example.json"
    raw = json.loads(root.read_text(encoding="utf-8"))
    assert set(raw) == {"repos", "questions"}
    questions = select_questions(
        [BenchQuestion.model_validate(item) for item in raw["questions"]],
        band="fake",
    )
    assert [question.id for question in questions] == ["E03"]
    assert load_questions(root)[0].id == "E01"
    assert [entry.repo_root for entry in load_inventory(root)] == [
        "shop/checkout",
        "shop/pricing",
    ]
    assert [entry.service_names for entry in load_inventory(root)][0] == ("checkout-handler",)


def _trace(hints: list[dict[str, object]], entries: list[dict[str, object]]) -> dict[str, object]:
    from tests.benchmark.model import BenchQuestion

    return {
        "run_id": "r-1",
        "question": BenchQuestion(
            id="Q1",
            band="accurate",
            query="q",
            expected_services_top_k=(),
            expected_evidence={},
        ).model_dump(mode="json"),
        "routing": {"hints": hints, "inventory_digest": "d"},
        "evidence": {"entries": entries, "total": len(entries), "truncated": False},
        "turn": {"action": "pull", "done": True},
        "db": {"before": {}, "after": {}},
        "ledger": [],
        "timings_ms": {},
        "environment": {},
    }


def _hint(datasource_id: str, reason: str) -> dict[str, object]:
    return {"datasource_id": datasource_id, "rank": 1, "reason": reason}


def _row(datasource: str) -> dict[str, object]:
    return {"ref": f"{datasource}:1", "source": "row", "datasource": datasource}


def test_activity_hint_hit_when_evidence_lands_on_hot() -> None:
    """Evidence from a hot-marked datasource counts as an activity hit."""
    from tests.benchmark.trace import analyze_trace

    verdict = analyze_trace(
        _trace([_hint("shop", "ref:orders hot"), _hint("billing", "ref:orders")], [_row("shop")])
    )
    assert verdict.checks["activity_hint_hit"] is True
    assert verdict.passed is True


def test_activity_hint_miss_fails_with_reason() -> None:
    """Evidence only from cold datasources misses the hot set and fails."""
    from tests.benchmark.trace import analyze_trace

    verdict = analyze_trace(_trace([_hint("shop", "ref:orders hot")], [_row("billing")]))
    assert verdict.checks["activity_hint_hit"] is False
    assert verdict.passed is False
    assert "evidence missed the hot set" in verdict.notes


def test_activity_hint_vacuous_without_hot_hints() -> None:
    """No hot marks means nothing to test: vacuous pass with a reason."""
    from tests.benchmark.trace import analyze_trace

    verdict = analyze_trace(_trace([_hint("shop", "ref:orders")], [_row("shop")]))
    assert verdict.checks["activity_hint_hit"] is True
    assert "no hot hints to test" in verdict.notes
    assert verdict.passed is True
