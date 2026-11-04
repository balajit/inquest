"""Lexical code search. Files in, ranked CodeHit rows out.

The corpus is file-level: each document scores with BM25 over
identifier-aware tokens, the best line anchors the hit for tiers and
snippets, and parsed symbols narrow that anchor to a symbol_ref when the
caller passes them. One hit per file, best first, deterministic for fixed
inputs. Queries that tokenize to nothing match nothing.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.bm25 import score_documents
from inquest.code_intel.model import CodeHit, CodeSymbol, RevisionScope
from inquest.code_intel.ranking import HitSignal, rank_hits
from inquest.code_intel.tokenizer import query_terms, split_identifiers
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

MAX_SNIPPET_CHARS = 200

logger = get_logger(__name__)


class CodeSearchDocument(BaseModel):
    """One searchable file. Owned by the search port, never shared."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class CodeSearchRequest(BaseModel):
    """Search this corpus for that query. Owned by the search port."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout being searched.")
    query: str = Field(description="Natural-language or identifier query.")
    documents: list[CodeSearchDocument] = Field(description="Corpus, usually one entry per file.")
    symbols: list[CodeSymbol] = Field(
        default_factory=list, description="Parsed symbols for anchor narrowing."
    )
    limit: int = Field(default=20, ge=1, description="Max hits kept after ranking.")
    min_score_fraction: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Floor as a fraction of the best score."
    )


class CodeSearchResult(BaseModel):
    """Ranked hits plus the terms that produced them. Owned by the search port."""

    model_config = ConfigDict(frozen=True)

    hits: list[CodeHit] = Field(default_factory=list, description="Best first.")
    query_terms: list[str] = Field(default_factory=list, description="Terms BM25 scored.")


@runtime_checkable
class CodeSearchPort(Protocol):
    """Rank corpus files against a query. Pure function of the request."""

    def search(self, request: CodeSearchRequest) -> CodeSearchResult:
        """Return ranked hits; empty query or corpus yields no hits."""
        ...


def _best_line(text: str, terms: list[str]) -> tuple[int, str]:
    """Anchor line: most distinct query terms hit, ties go to the first line."""
    best_no, best_hits, best_text = 1, -1, ""
    for number, raw in enumerate(text.splitlines(), 1):
        tokens = set(split_identifiers(raw))
        hits = sum(1 for term in terms if term in tokens)
        if hits > best_hits:
            best_no, best_hits, best_text = number, hits, raw.strip()
    return best_no, best_text[:MAX_SNIPPET_CHARS]


def _node_kind(line: str) -> str:
    """Lexical shape of the anchor: definitions name themselves, else a line."""
    stripped = line.strip()
    if stripped.startswith(("def ", "async def ")):
        return "def"
    if stripped.startswith("class "):
        return "class"
    return "line"


def _narrow_symbol(
    symbols: list[CodeSymbol], path: str, line: int, order: dict[int, int]
) -> CodeSymbol | None:
    """Narrowest symbol spanning the anchor line; input order breaks ties."""
    best: CodeSymbol | None = None
    best_key: tuple[int, int] | None = None
    for symbol in symbols:
        if symbol.path != path or not symbol.start_line <= line <= symbol.end_line:
            continue
        key = (symbol.end_line - symbol.start_line, order[id(symbol)])
        if best_key is None or key < best_key:
            best, best_key = symbol, key
    return best


@traced("code.search_documents")
@timed("code.search_documents")
def search_documents(
    documents: list[CodeSearchDocument],
    symbols: list[CodeSymbol],
    query: str,
    *,
    limit: int = 20,
    min_score_fraction: float = 0.0,
) -> CodeSearchResult:
    """Run the pipeline: tokenize, BM25, anchor, tier-rank, attach symbols."""
    logger.debug(
        "search request received doc_count=%d symbol_count=%d query_chars=%d limit=%d",
        len(documents),
        len(symbols),
        len(query),
        limit,
    )
    terms = query_terms(query)
    if not terms or not documents:
        logger.debug("search response assembled hit_count=0 term_count=%d", len(terms))
        return CodeSearchResult(hits=[], query_terms=terms)
    tokenized = [split_identifiers(document.text) for document in documents]
    scores = score_documents(tokenized, terms)
    order = {id(symbol): index for index, symbol in enumerate(symbols)}
    signals: list[HitSignal] = []
    anchors: list[tuple[int, str]] = []
    for document, score in zip(documents, scores, strict=True):
        if score <= 0:
            continue
        number, snippet = _best_line(document.text, terms)
        anchors.append((number, snippet))
        name = document.path.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0] if "." in name else name
        signals.append(
            HitSignal(
                rel=document.path,
                stem=stem,
                name=name,
                match_line=snippet,
                terms=tuple(terms),
                bm25_score=score,
            )
        )
    hits: list[CodeHit] = []
    for rank_index in rank_hits(signals, min_score_fraction=min_score_fraction, limit=limit):
        signal = signals[rank_index]
        number, snippet = anchors[rank_index]
        narrowed = _narrow_symbol(symbols, signal.rel, number, order)
        hits.append(
            CodeHit(
                path=signal.rel,
                line=number,
                node_kind=_node_kind(snippet),
                snippet=snippet,
                score=signal.bm25_score,
                symbol_ref=narrowed.ref if narrowed is not None else None,
            )
        )
    result = CodeSearchResult(hits=hits, query_terms=terms)
    return result


class CodeSearchService:
    """In-memory search port implementation. No boot state; builder-owned."""

    @traced("code.search")
    @timed("code.search")
    def search(self, request: CodeSearchRequest) -> CodeSearchResult:
        """Rank the request corpus. Pure function of the request."""
        result = search_documents(
            request.documents,
            request.symbols,
            request.query,
            limit=request.limit,
            min_score_fraction=request.min_score_fraction,
        )
        logger.info(
            "search completed repo_ref=%s revision=%s hits=%d",
            request.scope.repo_ref,
            request.scope.revision,
            len(result.hits),
        )
        return result


__all__ = [
    "CodeSearchDocument",
    "CodeSearchPort",
    "CodeSearchRequest",
    "CodeSearchResult",
    "CodeSearchService",
    "search_documents",
]
