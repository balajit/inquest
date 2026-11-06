"""Corpus extraction pipeline. Per-file isolation, recorded failures, fallback retry.

Each document parses independently: a Python-level failure records the file
name and retries once through the regex fallback extractor. Native crashes
(segfaults) bypass try/except by construction — extract_corpus_isolated in
the isolated module runs the same pass in worker subprocesses and turns a
dead worker into recorded FileFailure rows instead of process death.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.java.boundary import (
    JavaBoundaryResult,
    extract_java_boundary,
    extract_java_boundary_fallback,
)
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


class FileFailure(BaseModel):
    """One file that failed a stage, with its name attached."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file that failed.")
    error: str = Field(description="Exception type and message, bounded.")
    stage: str = Field(description="extract or fallback.")


class CorpusExtraction(BaseModel):
    """One corpus pass. Failures carry filenames; nothing fails silently."""

    model_config = ConfigDict(frozen=True)

    results: dict[str, JavaBoundaryResult] = Field(
        default_factory=dict, description="Successful extractions by path."
    )
    failures: tuple[FileFailure, ...] = Field(
        default=(), description="Files that failed every stage, with names."
    )
    fallback_used: int = Field(default=0, ge=0, description="Files saved by fallback.")


def _bounded_error(exc: BaseException) -> str:
    """Exception type plus message, capped for logs and records."""
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def extract_corpus(documents: Sequence[tuple[str, str]]) -> CorpusExtraction:
    """Extract every document. Failures are recorded, then retried via fallback."""
    results: dict[str, JavaBoundaryResult] = {}
    failures: list[FileFailure] = []
    fallback_used = 0
    for path, text in documents:
        try:
            results[path] = extract_java_boundary(path, text)
            continue
        except Exception as exc:  # noqa: BLE001 - recorded, then retried
            first = _bounded_error(exc)
            logger.debug("boundary extract failed path=%s error=%s", path, first, exc_info=True)
        try:
            result = extract_java_boundary_fallback(path, text)
        except Exception as exc:  # noqa: BLE001 - recorded with filename
            error = _bounded_error(exc)
            logger.warning(
                "boundary fallback failed path=%s first_error=%s error=%s",
                path,
                first,
                error,
                exc_info=True,
            )
            failures.append(FileFailure(path=path, error=f"{first} | {error}", stage="fallback"))
            continue
        results[path] = result
        fallback_used += 1
        logger.debug("boundary fallback saved path=%s first_error=%s", path, first)
    logger.info(
        "corpus extracted files=%d ok=%d fallback=%d failed=%d",
        len(documents),
        len(results) - fallback_used,
        fallback_used,
        len(failures),
    )
    return CorpusExtraction(results=results, failures=tuple(failures), fallback_used=fallback_used)


__all__ = ["CorpusExtraction", "FileFailure", "extract_corpus"]
