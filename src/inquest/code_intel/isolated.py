"""Crash-isolated corpus extraction. Native faults become typed misses.

extract_corpus is fast but shares the process: a tree-sitter native fault
kills the interpreter outright (no Python exception, no traceback, exit 139).
This module runs the same extract-then-fallback pass in short-lived worker
subprocesses, one batch per worker. A dead or hung worker loses only its
batch, which splits in half recursively until every survivor is extracted
and every fatal file is a recorded FileFailure with stage="worker".

Deterministic: batches follow input order, retries split by position, and
merged results preserve first-seen order. Timeouts bound every worker so a
hang degrades to misses, never a stall.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.java.boundary import JavaBoundaryResult
from inquest.code_intel.pipeline import CorpusExtraction, FileFailure, extract_corpus
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)

_WORKER_FLAG = "--worker"


class _WorkerFile(BaseModel):
    """One file as the worker receives it. Transport shape only."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1)
    text: str = Field(default="")


class _WorkerRequest(BaseModel):
    """Batch envelope on stdin. Transport shape only."""

    model_config = ConfigDict(frozen=True)

    files: list[_WorkerFile] = Field(default_factory=list)


def _worker_command() -> list[str]:
    """Interpreter plus this module in worker mode. Same venv, no shell."""
    return [sys.executable, "-m", "inquest.code_intel.isolated", _WORKER_FLAG]


def _run_worker() -> int:
    """Extract one stdin batch, write the envelope to stdout. Exit 0 or 2."""
    try:
        raw = sys.stdin.buffer.read()
        request = _WorkerRequest.model_validate(json.loads(raw.decode("utf-8")))
    except Exception as exc:  # noqa: BLE001 - malformed coordinator input is fatal
        sys.stderr.write(f"worker refusing malformed batch: {type(exc).__name__}\n")
        return 2
    outcome = extract_corpus([(item.path, item.text) for item in request.files])
    envelope = {
        "results": {
            path: result.model_dump(mode="json") for path, result in outcome.results.items()
        },
        "failures": [failure.model_dump(mode="json") for failure in outcome.failures],
        "fallback_used": outcome.fallback_used,
    }
    sys.stdout.write(json.dumps(envelope))
    return 0


def _decode_envelope(data: bytes, paths: Sequence[str]) -> CorpusExtraction:
    """Rebuild a worker envelope or raise. Anything off loses the batch."""
    try:
        envelope = json.loads(data.decode("utf-8"))
        results = {
            path: JavaBoundaryResult.model_validate(item)
            for path, item in envelope["results"].items()
        }
        failures = tuple(FileFailure.model_validate(item) for item in envelope.get("failures", []))
        fallback_used = int(envelope.get("fallback_used", 0))
    except Exception as exc:  # noqa: BLE001 - partial stdout is not salvageable
        raise ValueError(f"unreadable worker envelope: {type(exc).__name__}") from exc
    ordered = {path: results[path] for path in paths if path in results}
    return CorpusExtraction(results=ordered, failures=failures, fallback_used=fallback_used)


def _run_batch(
    batch: Sequence[tuple[str, str]],
    timeout_seconds: float,
) -> CorpusExtraction:
    """Run one batch in a worker. Worker death, hang, or garbage loses it."""
    payload = json.dumps({"files": [{"path": path, "text": text} for path, text in batch]}).encode(
        "utf-8"
    )
    try:
        completed = subprocess.run(  # noqa: S603 - argv list, same venv, no shell
            _worker_command(),
            input=payload,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise _BatchLost(f"WorkerTimeout: {len(batch)} files after {timeout_seconds}s") from None
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace")[-200:]
        raise _BatchLost(f"WorkerDied: exit {completed.returncode} {detail}".strip())
    try:
        return _decode_envelope(completed.stdout, [path for path, _ in batch])
    except ValueError as exc:
        raise _BatchLost(str(exc)) from exc


class _BatchLost(Exception):
    """One worker batch produced nothing usable. The coordinator splits it."""


def _timeout_for(count: int, per_file: float, floor: float) -> float:
    """Batch deadline from file count. The floor covers interpreter startup."""
    return max(floor, count * per_file)


def _extract_split(
    documents: Sequence[tuple[str, str]],
    per_file_timeout_seconds: float,
    min_batch_timeout_seconds: float,
) -> CorpusExtraction:
    """Extract recursively: lost batches halve until single files fail typed."""
    if len(documents) <= 1:
        if not documents:
            return CorpusExtraction(results={}, failures=(), fallback_used=0)
        path = documents[0][0]
        try:
            return _run_batch(
                documents,
                _timeout_for(1, per_file_timeout_seconds, min_batch_timeout_seconds),
            )
        except _BatchLost as exc:
            logger.warning(
                "worker lost single file path=%s error=%s", path, str(exc), exc_info=True
            )
            failure = FileFailure(path=path, error=str(exc)[:200], stage="worker")
            return CorpusExtraction(results={}, failures=(failure,), fallback_used=0)
    try:
        return _run_batch(
            documents,
            _timeout_for(len(documents), per_file_timeout_seconds, min_batch_timeout_seconds),
        )
    except _BatchLost as exc:
        logger.warning(
            "worker lost batch files=%d error=%s; splitting",
            len(documents),
            str(exc)[:200],
            exc_info=True,
        )
        midpoint = len(documents) // 2
        first = _extract_split(
            documents[:midpoint], per_file_timeout_seconds, min_batch_timeout_seconds
        )
        second = _extract_split(
            documents[midpoint:], per_file_timeout_seconds, min_batch_timeout_seconds
        )
        merged = dict(first.results)
        merged.update(second.results)
        return CorpusExtraction(
            results=merged,
            failures=first.failures + second.failures,
            fallback_used=first.fallback_used + second.fallback_used,
        )


def extract_corpus_isolated(
    documents: Sequence[tuple[str, str]],
    *,
    batch_size: int = 50,
    per_file_timeout_seconds: float = 5.0,
    min_batch_timeout_seconds: float = 30.0,
) -> CorpusExtraction:
    """Extract every document with crash isolation. Same shape as extract_corpus.

    Batches run in worker subprocesses in input order; dead or hung batches
    split recursively, so a native fault costs one batch, never the corpus.
    Fatal files return as FileFailure rows with stage="worker": typed misses
    with filenames, never silent drops and never process death.
    """
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    docs = list(documents)
    merged_results: dict[str, JavaBoundaryResult] = {}
    merged_failures: list[FileFailure] = []
    fallback_used = 0
    worker_deaths = 0
    for start in range(0, len(docs), batch_size):
        outcome = _extract_split(
            docs[start : start + batch_size],
            per_file_timeout_seconds,
            min_batch_timeout_seconds,
        )
        merged_results.update(outcome.results)
        merged_failures.extend(outcome.failures)
        fallback_used += outcome.fallback_used
        worker_deaths += sum(1 for failure in outcome.failures if failure.stage == "worker")
    logger.info(
        "corpus isolated files=%d ok=%d fallback=%d failed=%d worker_deaths=%d",
        len(docs),
        len(merged_results) - fallback_used,
        fallback_used,
        len(merged_failures),
        worker_deaths,
    )
    return CorpusExtraction(
        results=merged_results,
        failures=tuple(merged_failures),
        fallback_used=fallback_used,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for `python -m inquest.code_intel.isolated --worker`."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == [_WORKER_FLAG]:
        return _run_worker()
    sys.stderr.write("usage: python -m inquest.code_intel.isolated --worker < batch.json\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["extract_corpus_isolated", "main"]
