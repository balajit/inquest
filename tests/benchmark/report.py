"""Report writing. Operator directory only; never committed."""

from __future__ import annotations

import datetime
import json
from pathlib import Path


def _utc_now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def write_report(report: dict[str, object], out_dir: str | Path) -> Path:
    """Write one run file plus a trend line. Returns the run file path."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamped = _utc_now().replace(":", "").replace("+", "")
    path = directory / f"run-{stamped}.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = report.get("summary", {})
    assert isinstance(summary, dict)
    trend = {
        "run_id": report.get("run_id", ""),
        "finished_at": _utc_now(),
        "passed": summary.get("passed", 0),
        "failed": summary.get("failed", 0),
        "skipped": summary.get("skipped", 0),
        "hint_hit_rate": summary.get("hint_hit_rate"),
        "activity_hint_hit_rate": summary.get("activity_hint_hit_rate"),
        "total_ms": summary.get("total_ms", 0),
    }
    with (directory / "trend.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(trend, sort_keys=True) + "\n")
    return path


def write_reverdict(
    trace_path: str | Path, verdict: dict[str, object], out_dir: str | Path
) -> Path:
    """Write a re-derived verdict next to its trace. The trace itself never changes."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stem = Path(trace_path).stem
    path = directory / f"{stem}.reverdict.json"
    path.write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


__all__ = ["write_report", "write_reverdict"]
