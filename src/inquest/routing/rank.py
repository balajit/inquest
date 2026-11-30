"""Deterministic repo ranking. Pure: same request plus inventory, same ranking.

Per-field BM25 over service names, curated descriptions, and exposed paths,
with owned-noun and path references as the grounding gate. BM25 orders within
each field, field weights fuse the signals, ties break on repo_root. Aliases
are deprecated and never scored.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from inquest.code_intel.bm25 import score_documents
from inquest.code_intel.tokenizer import query_terms, split_identifiers
from inquest.routing.evidence import TableEvidence, evidence_for_table
from inquest.routing.model import RepoEntry, RepoHint, RoutingRequest, RoutingResult

_REF_WEIGHT = 100.0
_PATH_WEIGHT = 0.5
_NAME_WEIGHT = 0.3
_DESC_WEIGHT = 0.2
_KIND_WEIGHT = 1.0

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_CAMEL_PATTERN = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
_PLACEHOLDER_PATTERN = re.compile(r"\{[^}]*\}|:[A-Za-z0-9_]+")

_PATH_REF_KINDS = frozenset({"path", "api", "route", "endpoint", "url"})


def _tokens(text: str) -> frozenset[str]:
    """Casefolded alphanumeric tokens. No stemming, no stopwords."""
    return frozenset(_TOKEN_PATTERN.findall(text.lower()))


def _split_camel(name: str) -> list[str]:
    """Split on case, digit, and non-alphanumeric boundaries, lowercased."""
    return [piece.lower() for piece in _CAMEL_PATTERN.findall(name)]


def _stem(token: str) -> str:
    """Singularize a simple plural unless it ends in ss, us, or is."""
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def _ref_head(value: str) -> str:
    """Head token of a reference value. table:pk grounds on the table."""
    return value.split(":", 1)[0].strip().casefold()


def _path_tokens(entry: RepoEntry) -> frozenset[str]:
    """Exposed-path segment tokens. Templates stripped, placeholders dropped."""
    tokens: set[str] = set()
    for path in entry.exposed_paths:
        cleaned = _PLACEHOLDER_PATTERN.sub(" ", path)
        tokens.update(split_identifiers(cleaned))
    return frozenset({_stem(token) for token in tokens})


def _name_doc(entry: RepoEntry) -> list[str]:
    """Stemmed name document for BM25."""
    return [_stem(token) for token in split_identifiers(" ".join(entry.service_names))]


def _desc_doc(entry: RepoEntry) -> list[str]:
    """Stemmed curated document for BM25: summary plus responsibilities plus workflows."""
    curated = " ".join(
        part for part in (entry.summary, entry.responsibilities, entry.workflows) if part
    )
    return [_stem(token) for token in split_identifiers(curated)]


def _path_doc(entry: RepoEntry) -> list[str]:
    """Stemmed exposed-path document for BM25. Empty when nothing is served."""
    tokens: list[str] = []
    for path in entry.exposed_paths:
        cleaned = _PLACEHOLDER_PATTERN.sub(" ", path)
        tokens.extend(_stem(token) for token in split_identifiers(cleaned))
    return tokens


def _reference_matches(request: RoutingRequest, entry: RepoEntry) -> list[str]:
    """Owned nouns hit by frame references. Investigation refs never match."""
    owned = {_token for noun in entry.owns for _token in _tokens(noun)}
    owned_stems = {_stem(token) for token in owned}
    hits: list[str] = []
    for ref in request.references:
        if ref.kind.casefold() == "investigation":
            continue
        head = _ref_head(ref.value)
        if head and _stem(head) in owned_stems:
            hits.append(head)
    return sorted(set(hits))


def _path_reference_matches(request: RoutingRequest, entry: RepoEntry) -> list[str]:
    """Path-kind refs hit by exposed paths. Investigation refs never match."""
    if not entry.exposed_paths:
        return []
    served = _path_tokens(entry)
    if not served:
        return []
    hits: list[str] = []
    for ref in request.references:
        kind = ref.kind.casefold()
        if kind == "investigation" or kind not in _PATH_REF_KINDS:
            continue
        head = _ref_head(ref.value)
        if not head:
            continue
        wanted = {_stem(token) for token in split_identifiers(head)}
        if wanted & served:
            hits.append(head)
    return sorted(set(hits))


def _name_matches(
    query: list[str], doc: list[str], stop: frozenset[str] = frozenset()
) -> list[str]:
    """Original query tokens whose stem the name document serves. Same stems as BM25."""
    served = set(doc) - stop
    return sorted({token for token in query if _stem(token) in served})


def _description_matches(
    query: list[str], doc: list[str], stop: frozenset[str] = frozenset()
) -> list[str]:
    """Original query tokens whose stem the description document serves."""
    served = set(doc) - stop
    return sorted({token for token in query if _stem(token) in served})


def _path_matches(
    query: list[str], doc: list[str], stop: frozenset[str] = frozenset()
) -> list[str]:
    """Original query tokens whose stem the exposed-path document serves."""
    served = set(doc) - stop
    return sorted({token for token in query if _stem(token) in served})


def _field_stop(docs: list[list[str]]) -> frozenset[str]:
    """Terms served by most docs in one field. Ubiquitous tokens never ground."""
    doc_freq: dict[str, int] = {}
    for doc in docs:
        for token in set(doc):
            doc_freq[token] = doc_freq.get(token, 0) + 1
    threshold = max(1, len(docs) // 2)
    return frozenset(token for token, count in doc_freq.items() if count > threshold)


_EVIDENCE_ROW_BOOST = 0.25
"""Advisory boost when an owned noun carries live rows. Below name weight, above noise."""

_EVIDENCE_REFUSED_PENALTY = 0.25
"""Deprioritize within equal standing on grant refusal. Never drops a grounded repo."""


def _evidence_for_entry(
    entry: RepoEntry,
    evidence: Mapping[str, Mapping[str, TableEvidence]] | None,
) -> tuple[float, list[str]]:
    """Advisory score plus meta reasons for one entry's owns. No evidence reads blind."""
    if not evidence or not entry.owns or not entry.datasource_ids:
        return 0.0, []
    rows = False
    refused = False
    guarded = False
    timed_out = False
    trends: set[str] = set()
    for noun in entry.owns:
        head = noun.split(":", 1)[0].strip()
        if not head:
            continue
        if "." in head:
            schema, _, table = head.partition(".")
            schema_name: str | None = schema.strip() or None
            table_name = table.strip()
        else:
            schema_name, table_name = None, head
        if not table_name:
            continue
        for datasource_id in entry.datasource_ids:
            table_map = evidence.get(datasource_id)
            if not table_map:
                continue
            found = evidence_for_table(table_map, schema_name, table_name)
            if found is None:
                continue
            if found.outcome == "refused":
                refused = True
            elif found.outcome == "timeout":
                timed_out = True
            elif found.outcome == "guarded":
                guarded = True
            if found.row_count is not None and found.row_count > 0:
                rows = True
            if found.trend:
                trends.add(found.trend)
    score = 0.0
    reasons: list[str] = []
    if rows:
        score += _EVIDENCE_ROW_BOOST
        reasons.append("meta:rows")
    if refused:
        score -= _EVIDENCE_REFUSED_PENALTY
        reasons.append("meta:refused")
    elif guarded:
        reasons.append("meta:counts-guarded")
    elif timed_out:
        reasons.append("meta:counts-timeout")
    for trend in sorted(trends):
        reasons.append(f"meta:{trend}")
    return score, reasons


def rank_services(
    request: RoutingRequest,
    inventory: tuple[RepoEntry, ...],
    evidence: Mapping[str, Mapping[str, TableEvidence]] | None = None,
) -> RoutingResult:
    """Rank inventory repos by per-field BM25 plus grounded refs. Ties break on repo_root."""
    query_stems = [_stem(term) for term in query_terms(request.query)]
    name_raw = [_name_doc(entry) for entry in inventory]
    desc_raw = [_desc_doc(entry) for entry in inventory]
    path_raw = [_path_doc(entry) for entry in inventory]
    stop_name = _field_stop(name_raw)
    stop_desc = _field_stop(desc_raw)
    stop_path = _field_stop(path_raw)
    query_terms_raw = query_terms(request.query)
    query_name = [token for token in query_stems if token not in stop_name]
    query_desc = [token for token in query_stems if token not in stop_desc]
    query_path = [token for token in query_stems if token not in stop_path]
    reason_name = [token for token in query_terms_raw if _stem(token) not in stop_name]
    reason_desc = [token for token in query_terms_raw if _stem(token) not in stop_desc]
    reason_path = [token for token in query_terms_raw if _stem(token) not in stop_path]
    name_docs = [[token for token in doc if token not in stop_name] for doc in name_raw]
    desc_docs = [[token for token in doc if token not in stop_desc] for doc in desc_raw]
    path_docs = [[token for token in doc if token not in stop_path] for doc in path_raw]
    name_scores = score_documents(name_docs, query_name)
    desc_scores = score_documents(desc_docs, query_desc)
    path_scores = score_documents(path_docs, query_path)
    scored: list[tuple[float, list[str], RepoEntry]] = []
    for position, entry in enumerate(inventory):
        score = 0.0
        reasons: list[str] = []
        ref_hits = _reference_matches(request, entry)
        if ref_hits:
            score += _REF_WEIGHT
            reasons.append(f"ref:{','.join(ref_hits)}")
        path_ref_hits = _path_reference_matches(request, entry)
        if path_ref_hits and not ref_hits:
            score += _REF_WEIGHT
            reasons.append(f"ref:{','.join(path_ref_hits)}")
        elif path_ref_hits:
            reasons.append(f"ref:{','.join(path_ref_hits)}")
        if path_scores[position] > 0:
            score += _PATH_WEIGHT * path_scores[position]
            path_hits = _path_matches(reason_path, path_docs[position])
            if path_hits:
                reasons.append(f"path:{','.join(path_hits)}")
        if name_scores[position] > 0:
            score += _NAME_WEIGHT * name_scores[position]
            name_hits = _name_matches(reason_name, name_docs[position])
            if name_hits:
                reasons.append(f"name:{','.join(name_hits)}")
        if desc_scores[position] > 0:
            score += _DESC_WEIGHT * desc_scores[position]
            desc_hits = _description_matches(reason_desc, desc_docs[position])
            if desc_hits:
                reasons.append(f"desc:{','.join(desc_hits)}")
        if (ref_hits or path_ref_hits) and request.kind.strip().casefold() == "lookup":
            score += _KIND_WEIGHT
            reasons.append("kind:lookup")
        evidence_boost, evidence_reasons = _evidence_for_entry(entry, evidence)
        if evidence_boost:
            score += evidence_boost
        reasons.extend(evidence_reasons)
        if score > 0:
            scored.append((score, reasons, entry))
    scored.sort(key=lambda item: (-item[0], item[2].repo_root))
    hints = [
        RepoHint(
            repo_root=entry.repo_root,
            rank=position,
            reason=" + ".join(reasons),
        )
        for position, (_, reasons, entry) in enumerate(scored, start=1)
    ]
    return RoutingResult(tenant_id=request.tenant_id, hints=tuple(hints))


__all__ = ["rank_services"]
