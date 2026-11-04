"""Identifier-aware tokenization for code search. Adapted, never copied.

Each word chunk emits itself plus its snake_case parts plus its camelCase
parts, all lowercased, order-stable and deduplicated. Single letters drop out
(loop variables match everything); digits stay. Queries additionally lose
natural-language stopwords, which are never code content.
"""

from __future__ import annotations

import re

_NL_STOPWORDS = frozenset(
    {
        "what",
        "which",
        "where",
        "when",
        "how",
        "why",
        "who",
        "does",
        "do",
        "did",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "has",
        "have",
        "had",
        "will",
        "would",
        "can",
        "could",
        "should",
        "may",
        "might",
        "must",
        "shall",
        "defined",
        "located",
        "found",
        "used",
        "called",
        "named",
        "file",
        "files",
        "code",
        "show",
        "find",
        "give",
        "tell",
        "explain",
        "describe",
        "list",
        "get",
        "the",
        "a",
        "an",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "with",
        "and",
        "or",
        "not",
        "no",
        "it",
        "its",
        "this",
        "that",
        "there",
        "here",
        "from",
        "by",
        "as",
    }
)

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def split_identifiers(text: str) -> list[str]:
    """Split text into searchable tokens. Order-stable, deduplicated."""

    def _emit(token: str, seen: set[str], out: list[str]) -> None:
        lowered = token.lower()
        if not lowered or lowered in seen:
            return
        if len(lowered) < 2 and not lowered.isdigit():
            return
        seen.add(lowered)
        out.append(lowered)

    out: list[str] = []
    seen: set[str] = set()
    for chunk in _WORD_RE.findall(text or ""):
        _emit(chunk, seen, out)
        for part in chunk.split("_"):
            _emit(part, seen, out)
            for sub in _CAMEL_BOUNDARY_RE.split(part):
                _emit(sub, seen, out)
    return out


def query_terms(query: str) -> list[str]:
    """Query terms exactly as BM25 sees them: split, then stopwords out."""
    return [term for term in split_identifiers(query or "") if term not in _NL_STOPWORDS]
