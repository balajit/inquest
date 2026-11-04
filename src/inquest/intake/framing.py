"""Deterministic framing: normalize, fingerprint, extract, classify. No I/O.

Kind resolution is carve-outs first: an investigation id forces lookup,
platform-subject text forces meta, everything else is an incident. Reference
extraction is precision-ordered; unmatched prose is dropped, never guessed.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from inquest.intake.model import FrameReference, JobKind
from inquest.intake.vocabulary import VocabularySnapshot, bind_term_name

_FULL_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_INVESTIGATION_RE = re.compile(rf"\b(?:i-[0-9a-fA-F]+|{_FULL_UUID})\b")
_TABLE_PK_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*:[A-Za-z0-9_$]+$")
_STRUCTURED_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_$]*[_$][A-Za-z0-9_$]*|\d+)$")
_WORD_RE = re.compile(r"[A-Za-z0-9_$]+(?::[A-Za-z0-9_$]+)?|\d+")
_META_WORDS = frozenset(
    {
        "investigation",
        "investigations",
        "probe",
        "probes",
        "frame",
        "frames",
        "triage",
        "orchestrator",
    }
)
_STRIP_CHARS = ".,;:!?\"'()[]{}"


def normalize_problem(text: str) -> str:
    """Canonical problem text: NFKC, whitespace-collapsed, stripped, lowered."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()


def fingerprint_problem(tenant_id: str, text: str) -> tuple[str, str]:
    """Deterministic (frame_id, fingerprint). Tenant bounds the identity."""
    digest = hashlib.sha256(f"{tenant_id}\x00{normalize_problem(text)}".encode()).hexdigest()
    return f"frm_{digest[:16]}", digest


def _table_index(vocabulary: VocabularySnapshot) -> dict[str, set[str]]:
    """Lowered table name to lowered column names, over the snapshot union."""
    index: dict[str, set[str]] = {}
    for entry in vocabulary.tables:
        index.setdefault(entry.table.casefold(), set()).update(
            column.casefold() for column in entry.columns
        )
    return index


def _classify_token(token: str, vocabulary: VocabularySnapshot | None) -> tuple[str, str] | None:
    """One token to one (kind, value). None means unmatched prose."""
    if vocabulary is None:
        if _TABLE_PK_RE.match(token):
            return ("term", token)
        if _STRUCTURED_RE.match(token):
            return ("term", token)
        return None
    lowered = token.casefold()
    tables = _table_index(vocabulary)
    datasources = {datasource.casefold() for datasource in vocabulary.datasources}
    head, separator, tail = token.partition(":")
    if separator and head.casefold() in tables:
        columns = tables[head.casefold()]
        if tail.casefold() in columns:
            return ("column", token)
        return ("table", token)
    if lowered in tables:
        return ("table", token)
    if lowered in datasources:
        return ("datasource", token)
    canonical = bind_term_name(vocabulary.terms, token)
    if canonical is not None:
        return ("term", canonical)
    if _TABLE_PK_RE.match(token):
        return ("term", token)
    if _STRUCTURED_RE.match(token):
        return ("term", token)
    return None


def extract_references(
    text: str, vocabulary: VocabularySnapshot | None = None
) -> tuple[FrameReference, ...]:
    """Precision-ordered refs: investigation ids, grounded kinds, structured terms.

    Bare English words match nothing and are dropped — without vocabulary,
    only machine-shaped mentions qualify. Duplicates collapse case-insensitively,
    first form wins.
    """
    found: list[FrameReference] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, value: str) -> None:
        key = (kind, value.casefold())
        if key not in seen:
            seen.add(key)
            found.append(FrameReference(kind=kind, value=value))  # type: ignore[arg-type]

    for match in _INVESTIGATION_RE.finditer(text):
        _add("investigation", match.group(0))
    for token in _WORD_RE.findall(text):
        word = token.strip(_STRIP_CHARS)
        if not word or (word.casefold() in {value for _, value in seen}):
            continue
        classified = _classify_token(word, vocabulary)
        if classified is not None:
            _add(*classified)
    return tuple(found)


def resolve_kind(text: str, references: tuple[FrameReference, ...]) -> JobKind:
    """Carve-outs first: investigation id forces lookup, meta words force meta."""
    if any(ref.kind == "investigation" for ref in references):
        return JobKind.LOOKUP
    lowered = {word.strip(_STRIP_CHARS).lower() for word in text.split()}
    if not lowered.isdisjoint(_META_WORDS):
        return JobKind.META_INVESTIGATION
    return JobKind.INCIDENT


__all__ = [
    "extract_references",
    "fingerprint_problem",
    "normalize_problem",
    "resolve_kind",
]
