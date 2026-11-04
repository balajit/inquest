"""Static fact resolution. Calls, field accesses, and embedded SQL, resolved.

Facts are static and deterministic: receivers resolve through declared types
in the same corpus, and anything dynamic, chained, or outside the corpus
resolves UNRESOLVED with its display name rather than a guess. This module
owns the port types and the service; per-language extraction lives beside it.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.grammars import UnsupportedLanguageError, language_for_path
from inquest.code_intel.model import (
    CodeSymbol,
    DbOperationRef,
    OutcomeStatus,
    RevisionScope,
    SymbolRef,
)
from inquest.code_intel.parse import OversizedSource, parse_source
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class CallEdge(BaseModel):
    """One static call site. Unresolved callees keep their display name."""

    model_config = ConfigDict(frozen=True)

    caller: SymbolRef = Field(description="Method or constructor holding the call.")
    callee: SymbolRef | None = Field(
        default=None, description="Resolved target; None when unresolved."
    )
    callee_name: str = Field(min_length=1, description="Display name, e.g. store.save.")
    line: int = Field(ge=1, description="Call-site line, 1-based.")
    status: OutcomeStatus = Field(description="RESOLVED, PARTIAL, or UNRESOLVED.")


class FieldAccess(BaseModel):
    """One static field read or write. Shadowed names never count as fields."""

    model_config = ConfigDict(frozen=True)

    accessor: SymbolRef = Field(description="Method or constructor holding the access.")
    field: SymbolRef | None = Field(
        default=None, description="Resolved field; None when unresolved."
    )
    name: str = Field(min_length=1, description="Field simple name.")
    line: int = Field(ge=1, description="Access line, 1-based.")
    write: bool = Field(default=False, description="True when the access assigns.")
    status: OutcomeStatus = Field(description="RESOLVED, PARTIAL, or UNRESOLVED.")


class CodeFactsDocument(BaseModel):
    """One source file for fact resolution. Owned by the facts port."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class CodeFactsRequest(BaseModel):
    """Resolve static facts over this corpus. Owned by the facts port."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout being resolved.")
    documents: list[CodeFactsDocument] = Field(description="Corpus, one entry per file.")
    datasource_id: str = Field(
        default="default", min_length=1, description="Datasource owning touched tables."
    )


class CodeFactsResult(BaseModel):
    """Resolved facts in walk order: file order, then line order."""

    model_config = ConfigDict(frozen=True)

    calls: list[CallEdge] = Field(default_factory=list)
    field_accesses: list[FieldAccess] = Field(default_factory=list)
    db_operations: list[DbOperationRef] = Field(default_factory=list)


@runtime_checkable
class CodeFactsPort(Protocol):
    """Resolve static facts over a corpus. Pure function of the request."""

    def resolve(self, request: CodeFactsRequest) -> CodeFactsResult:
        """Return calls, field accesses, and embedded-SQL operations."""
        ...


@traced("code.resolve_facts")
@timed("code.resolve_facts")
def resolve_facts(
    documents: list[CodeFactsDocument],
    symbols: list[CodeSymbol],
    scope: RevisionScope,
    datasource_id: str = "default",
) -> CodeFactsResult:
    """Run per-language resolvers over the corpus. Unknown suffixes are skipped."""
    logger.debug(
        "facts request received repo_ref=%s revision=%s docs=%d symbols=%d datasource_id=%s",
        scope.repo_ref,
        scope.revision,
        len(documents),
        len(symbols),
        datasource_id,
    )
    # Local import: language extractors import these port types, so the
    # top-level direction stays extractor <- pipeline, never the reverse.
    from inquest.code_intel.java.facts import resolve_java

    calls: list[CallEdge] = []
    accesses: list[FieldAccess] = []
    operations: list[DbOperationRef] = []
    by_language: dict[str, list[CodeFactsDocument]] = {}
    for document in documents:
        try:
            language = language_for_path(document.path)
        except UnsupportedLanguageError:
            continue
        by_language.setdefault(language.value, []).append(document)
    by_path: dict[str, list[CodeSymbol]] = {}
    for symbol in symbols:
        by_path.setdefault(symbol.path, []).append(symbol)
    python_documents = by_language.get("python", [])
    if python_documents:
        from inquest.code_intel.python.facts import resolve_python

        python_calls, python_accesses, python_operations = resolve_python(
            [(document.path, document.text) for document in python_documents],
            [symbol for document in python_documents for symbol in by_path.get(document.path, [])],
            scope,
            datasource_id,
        )
        calls.extend(python_calls)
        accesses.extend(python_accesses)
        operations.extend(python_operations)
    java_documents = by_language.get("java", [])
    if java_documents:
        java_calls, java_accesses, java_operations = resolve_java(
            [(document.path, document.text) for document in java_documents],
            [symbol for document in java_documents for symbol in by_path.get(document.path, [])],
            scope,
            datasource_id,
        )
        calls.extend(java_calls)
        accesses.extend(java_accesses)
        operations.extend(java_operations)
    return CodeFactsResult(calls=calls, field_accesses=accesses, db_operations=operations)


class CodeFactsService:
    """Facts port implementation. Parses, then resolves, all in memory."""

    @traced("code.facts.resolve")
    @timed("code.facts.resolve")
    def resolve(self, request: CodeFactsRequest) -> CodeFactsResult:
        """Parse the corpus for symbols, then resolve facts over both."""
        symbols: list[CodeSymbol] = []
        skipped: list[str] = []
        for document in request.documents:
            try:
                language_for_path(document.path)
                outcome = parse_source(request.scope, document.path, document.text)
            except (UnsupportedLanguageError, OversizedSource):
                skipped.append(document.path)
                continue
            symbols.extend(outcome.symbols)
        logger.trace(
            "corpus parsed files=%d symbols=%d skipped=%d skipped_paths=%s",
            len(request.documents),
            len(symbols),
            len(skipped),
            bounded(skipped),
        )
        result = resolve_facts(request.documents, symbols, request.scope, request.datasource_id)
        logger.info(
            "facts resolved repo_ref=%s revision=%s calls=%d db_operations=%d",
            request.scope.repo_ref,
            request.scope.revision,
            len(result.calls),
            len(result.db_operations),
        )
        return result


__all__ = [
    "CallEdge",
    "CodeFactsDocument",
    "CodeFactsPort",
    "CodeFactsRequest",
    "CodeFactsResult",
    "CodeFactsService",
    "FieldAccess",
    "resolve_facts",
]
