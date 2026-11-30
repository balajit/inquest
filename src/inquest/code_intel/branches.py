"""Branch-condition facts. Decisions with both arms, never inferred behavior.

Each decision point yields its exact condition text, a normalized AND-OR
tree, the taken and untaken line ranges, and a truth table over the
top-level conjuncts. This module owns the port types and the service;
per-language extraction lives beside it.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.grammars import UnsupportedLanguageError, language_for_path
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.parse import OversizedSource, parse_source
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class ComboRow(BaseModel):
    """One truth-table row. Outcome names the arm that executes."""

    model_config = ConfigDict(frozen=True)

    conjunct: str = Field(min_length=1, description="Conjunct assignment, e.g. A && NOT B.")
    value: bool = Field(description="Branch decision under this assignment.")
    outcome: str = Field(
        min_length=1, description="Arm taken: true-arm, false-arm, or arm start-end."
    )


class BranchFact(BaseModel):
    """One decision point. Static shape; no runtime claim."""

    model_config = ConfigDict(frozen=True)

    fact_id: str = Field(
        pattern=r"^[0-9a-f]{16}$", description="Stable: sha256 of path plus norm tree."
    )
    file: str = Field(min_length=1, description="Repo-relative file path.")
    line: int = Field(ge=1, description="Decision line, 1-based.")
    condition: str = Field(min_length=1, description="Exact condition source text.")
    norm_tree: str = Field(min_length=1, description="Normalized AND-OR text.")
    true_range: tuple[int, int] = Field(description="Taken arm span, inclusive lines.")
    false_range: tuple[int, int] = Field(description="Untaken arm span, inclusive lines.")
    combo_rows: tuple[ComboRow, ...] = Field(
        default=(), description="Binary-counting truth table, capped."
    )
    mutated_state: tuple[str, ...] = Field(
        default=(), description="Top-level statement summaries per range."
    )
    certainty: Literal["observed", "partial"] = Field(
        description="Partial when the table is capped or the scope unresolved."
    )
    truncated: bool = Field(default=False, description="True when combo rows were cut at the cap.")


class BranchDocument(BaseModel):
    """One source file for branch extraction. Owned by the branch port."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class BranchRequest(BaseModel):
    """Extract branch facts over this corpus. Owned by the branch port."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout being resolved.")
    documents: list[BranchDocument] = Field(description="Corpus, one entry per file.")


class BranchResult(BaseModel):
    """Branch facts in walk order: file order, then line order, then identity."""

    model_config = ConfigDict(frozen=True)

    facts: list[BranchFact] = Field(default_factory=list)


@runtime_checkable
class CodeBranchPort(Protocol):
    """Extract branch facts over a corpus. Pure function of the request."""

    def resolve(self, request: BranchRequest) -> BranchResult:
        """Return one fact per decision point, Java only for now."""
        ...


@traced("code.resolve_branches")
@timed("code.resolve_branches")
def resolve_branches(documents: list[BranchDocument], scope: RevisionScope) -> BranchResult:
    """Run per-language resolvers over the corpus. Unknown suffixes are skipped."""
    logger.debug(
        "branch request received repo_ref=%s revision=%s docs=%d",
        scope.repo_ref,
        scope.revision,
        len(documents),
    )
    # Local import: language extractors import these port types, so the
    # top-level direction stays extractor <- pipeline, never the reverse.
    from inquest.code_intel.java.branches import resolve_java_branches

    facts: list[BranchFact] = []
    by_language: dict[str, list[BranchDocument]] = {}
    for document in documents:
        try:
            language = language_for_path(document.path)
        except UnsupportedLanguageError:
            continue
        by_language.setdefault(language.value, []).append(document)
    java_documents = by_language.get("java", [])
    if java_documents:
        facts.extend(
            resolve_java_branches(
                [(document.path, document.text) for document in java_documents],
                scope,
            )
        )
    return BranchResult(facts=facts)


class CodeBranchService:
    """Branch port implementation. Parses, then extracts, all in memory."""

    @traced("code.branch.resolve")
    @timed("code.branch.resolve")
    def resolve(self, request: BranchRequest) -> BranchResult:
        """Guard sizes per file, then resolve over the survivors."""
        java_documents: list[BranchDocument] = []
        skipped: list[str] = []
        for document in request.documents:
            try:
                language_for_path(document.path)
                # Size guard only; symbols are discarded. One ceiling lives in
                # parse_source so the branch pass can never admit what facts refuse.
                parse_source(request.scope, document.path, document.text)
            except (UnsupportedLanguageError, OversizedSource):
                skipped.append(document.path)
                continue
            java_documents.append(document)
        result = resolve_branches(java_documents, request.scope)
        logger.trace(
            "branch corpus scanned files=%d facts=%d skipped=%d skipped_paths=%s",
            len(request.documents),
            len(result.facts),
            len(skipped),
            bounded(skipped),
        )
        logger.info(
            "branches resolved repo_ref=%s revision=%s facts=%d",
            request.scope.repo_ref,
            request.scope.revision,
            len(result.facts),
        )
        return result


__all__ = [
    "BranchDocument",
    "BranchFact",
    "BranchRequest",
    "BranchResult",
    "CodeBranchPort",
    "CodeBranchService",
    "ComboRow",
    "resolve_branches",
]
