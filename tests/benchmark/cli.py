"""Benchmark CLI. run executes the harness; analyze re-verdicts saved traces."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _run_command(args: argparse.Namespace) -> int:
    from tests.benchmark.questions import load_inventory, load_questions, select_questions
    from tests.benchmark.report import write_report
    from tests.benchmark.runner import build_corpus, run_benchmark

    questions = load_questions(args.questions)
    selected = select_questions(
        questions,
        tuple(args.only) if args.only else None,
        args.band,
    )
    inventory = load_inventory(args.corpus)
    corpus, _per_repo = build_corpus(args.estate, inventory)
    router_llm = None
    if args.router == "llm":
        from inquest.foundation.llm.config import LlmConfig
        from inquest.foundation.llm.core.factory import build_llm_client_for
        from inquest.foundation.resiliency import NotConfiguredError

        try:
            router_llm = build_llm_client_for(LlmConfig(), "routing")
        except NotConfiguredError as exc:
            print(f"llm router refused: {exc}", file=sys.stderr)
            print("set INQUEST_LLM_* in the environment and retry", file=sys.stderr)
            return 2
    report = run_benchmark(
        selected,
        inventory,
        args.estate,
        corpus,
        runs=args.runs,
        router_llm=router_llm,
    )
    out = write_report(report, args.out)
    summary = report["summary"]
    assert isinstance(summary, dict)
    print(f"wrote {out}")
    print(
        "passed={passed} failed={failed} skipped={skipped} hint_hit_rate={hhr}".format(
            passed=summary.get("passed"),
            failed=summary.get("failed"),
            skipped=summary.get("skipped"),
            hhr=summary.get("hint_hit_rate"),
        )
    )
    for verdict in report.get("verdicts", []):
        assert isinstance(verdict, dict)
        if not verdict.get("passed", True):
            print(f"FAIL {verdict.get('question_id')}: {verdict.get('notes', '')}")
    return 0 if summary.get("failed", 0) == 0 else 1


def _analyze_command(args: argparse.Namespace) -> int:
    from tests.benchmark.model import BenchQuestion
    from tests.benchmark.questions import load_questions
    from tests.benchmark.report import write_reverdict
    from tests.benchmark.trace import analyze_trace, diff_traces, normalize_trace

    by_id: dict[str, BenchQuestion] = {}
    if args.questions:
        for question in load_questions(args.questions):
            by_id[question.id] = question
    for trace_path in args.trace:
        trace = json.loads(Path(trace_path).read_text(encoding="utf-8"))
        assert isinstance(trace, dict)
        asked = trace.get("question", {})
        assert isinstance(asked, dict)
        question = by_id.get(str(asked.get("id", "")), BenchQuestion.model_validate(asked))
        verdict = analyze_trace(trace, question)
        print(f"{trace_path}: passed={verdict.passed} checks={verdict.checks}")
        if verdict.notes:
            print(f"  {verdict.notes}")
        if args.out:
            out = write_reverdict(trace_path, verdict.model_dump(mode="json"), args.out)
            print(f"  wrote {out}")
    if len(args.trace) == 2:
        first = json.loads(Path(args.trace[0]).read_text(encoding="utf-8"))
        second = json.loads(Path(args.trace[1]).read_text(encoding="utf-8"))
        differing = diff_traces(normalize_trace(first), normalize_trace(second))
        print(f"differing: {differing['differing'] or 'none'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """CLI with run and analyze subcommands. Env provides defaults."""
    parser = argparse.ArgumentParser(prog="bench", description="Inquest benchmark harness")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Execute questions against a checkout")
    run.add_argument("--estate", default=_env("INQUEST_BENCH_ESTATE", ""))
    run.add_argument("--questions", default=_env("INQUEST_BENCH_QUESTIONS", ""))
    run.add_argument("--corpus", default=_env("INQUEST_BENCH_CORPUS", ""))
    run.add_argument("--out", required=True, help="Output directory for the run file")
    run.add_argument("--only", action="append", default=[], help="Question id, repeatable")
    run.add_argument("--band", default=None)
    run.add_argument("--runs", type=int, default=2)
    run.add_argument(
        "--router",
        choices=("deterministic", "llm"),
        default=_env("INQUEST_BENCH_ROUTER", "deterministic"),
        help="deterministic ranker, or the LLM judge built from INQUEST_LLM_* env",
    )
    run.set_defaults(func=_run_command)
    analyze = sub.add_parser("analyze", help="Re-verdict saved traces without rerunning")
    analyze.add_argument("--trace", action="append", required=True)
    analyze.add_argument("--questions", default=_env("INQUEST_BENCH_QUESTIONS", ""))
    analyze.add_argument("--out", default="")
    analyze.set_defaults(func=_analyze_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse and dispatch. Returns the process exit code."""
    args = build_parser().parse_args(argv)
    for field in ("estate", "questions", "corpus"):
        if args.command == "run" and not getattr(args, field):
            print(f"missing --{field} (or INQUEST_BENCH_{field.upper()})", file=sys.stderr)
            return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_parser", "main"]
