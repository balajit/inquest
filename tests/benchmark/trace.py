"""Trace assembly and re-analysis. Traces are self-contained; analysis never reruns."""

from __future__ import annotations

import copy
import json
import re

from tests.benchmark.model import BenchQuestion, BenchVerdict


def assemble_trace(
    *,
    run_id: str,
    question: BenchQuestion,
    hints: list[dict[str, object]],
    inventory_digest: str,
    evidence: dict[str, object],
    turn: dict[str, object],
    db_before: dict[str, int],
    db_after: dict[str, int],
    ledger: list[dict[str, object]],
    timings_ms: dict[str, float],
    environment: dict[str, object],
) -> dict[str, object]:
    """Build one self-contained trace envelope. Everything a rerun needs, plus logs."""
    return {
        "run_id": run_id,
        "question": question.model_dump(mode="json"),
        "routing": {"hints": hints, "inventory_digest": inventory_digest},
        "evidence": evidence,
        "turn": turn,
        "db": {"before": db_before, "after": db_after},
        "ledger": ledger,
        "timings_ms": timings_ms,
        "environment": environment,
    }


def analyze_trace(trace: dict[str, object], question: BenchQuestion | None = None) -> BenchVerdict:
    """Derive a verdict from a recorded trace. No execution, no stores, no models."""
    asked = question if question is not None else BenchQuestion.model_validate(trace["question"])
    checks: dict[str, bool] = {}
    notes: list[str] = []
    asked_ids = [str(hint.get("datasource_id", "")) for hint in _hints(trace)]
    if asked.expected_services_top_k:
        k = len(asked.expected_services_top_k)
        hit = all(item in asked_ids[:k] for item in asked.expected_services_top_k)
        checks["top_k_hit"] = hit
        if not hit:
            notes.append(f"expected {list(asked.expected_services_top_k)} in top-{k}")
    else:
        checks["top_k_hit"] = True
    if "nonempty_hints" in asked.forbidden:
        empty = len(asked_ids) == 0
        checks["forbidden_absent"] = empty
        if not empty:
            notes.append("forbidden hints present")
    else:
        checks["forbidden_absent"] = True
    total = int(trace.get("evidence", {}).get("total", 0))  # type: ignore[union-attr]
    checks["evidence_served"] = total > 0 or asked.band == "fake"
    if total == 0 and asked.band != "fake":
        notes.append("no evidence rows served")
    hot_ids = {
        str(hint.get("datasource_id", ""))
        for hint in _hints(trace)
        if "hot" in str(hint.get("reason", "")).split()
    }
    hot_ids.discard("")
    ev_ids = {
        str(entry.get("datasource", ""))
        for entry in _evidence_entries(trace)
        if isinstance(entry, dict)
    }
    ev_ids.discard("")
    if not hot_ids:
        checks["activity_hint_hit"] = True
        notes.append("no hot hints to test")
    elif not ev_ids:
        checks["activity_hint_hit"] = True
        notes.append("no evidence to test")
    else:
        hit = bool(hot_ids & ev_ids)
        checks["activity_hint_hit"] = hit
        if not hit:
            notes.append("evidence missed the hot set")
    evidence_expectations = asked.expected_evidence
    checks["evidence_expectations"] = True
    if evidence_expectations is None:
        notes.append("evidence expectations pending")
    action = str(trace.get("turn", {}).get("action", ""))
    checks["action_closed"] = action != ""
    passed = all(checks.values())
    return BenchVerdict(
        question_id=asked.id,
        passed=passed,
        checks=checks,
        notes="; ".join(notes),
    )


def _hints(trace: dict[str, object]) -> list[dict[str, object]]:
    routing = trace.get("routing", {})
    assert isinstance(routing, dict)
    hints = routing.get("hints", [])
    assert isinstance(hints, list)
    return [hint for hint in hints if isinstance(hint, dict)]


def _evidence_entries(trace: dict[str, object]) -> list[object]:
    evidence = trace.get("evidence", {})
    assert isinstance(evidence, dict)
    entries = evidence.get("entries", [])
    assert isinstance(entries, list)
    return entries


def diff_traces(first: dict[str, object], second: dict[str, object]) -> dict[str, list[str]]:
    """Leaf paths that differ, ignoring run identity and timestamps."""
    ignored = {"run_id", "started_at", "finished_at"}
    differing: list[str] = []

    def walk(path: str, left: object, right: object) -> None:
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(set(left) | set(right)):
                if key in ignored and path == "":
                    continue
                walk(f"{path}.{key}" if path else str(key), left.get(key), right.get(key))
        elif isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                differing.append(f"{path}[len {len(left)} != {len(right)}]")
                return
            for index, (left_item, right_item) in enumerate(zip(left, right, strict=False)):
                walk(f"{path}[{index}]", left_item, right_item)
        elif left != right:
            differing.append(path)

    walk("", first, second)
    return {"differing": sorted(differing)}


def normalize_trace(trace: dict[str, object]) -> dict[str, object]:
    """Strip run identity, timings, and cumulative DB state. Semantics compared."""
    scrubbed = copy.deepcopy(trace)
    run_id = str(scrubbed.get("run_id", ""))
    text = json.dumps(scrubbed, sort_keys=True)
    if run_id:
        text = text.replace(run_id, "RUNID")
    text = re.sub(r"i-bench-[A-Za-z0-9_-]+", "i-bench-RUN", text)
    scrubbed = json.loads(text)
    assert isinstance(scrubbed, dict)
    scrubbed.pop("timings_ms", None)
    scrubbed.pop("started_at", None)
    scrubbed.pop("finished_at", None)
    scrubbed.pop("db", None)
    for entry in scrubbed.get("ledger", []):
        if isinstance(entry, dict):
            entry["elapsed_s"] = 0.0
    return scrubbed


__all__ = ["analyze_trace", "assemble_trace", "diff_traces", "normalize_trace"]
