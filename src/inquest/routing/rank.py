"""Deterministic service ranking. Pure: same request plus inventory, same ranking."""

from __future__ import annotations

import re

from inquest.routing.model import RepoEntry, RoutingRequest, RoutingResult, ScopeHint

_REF_WEIGHT = 100
_NAME_WEIGHT = 10
_KIND_WEIGHT = 1

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_CAMEL_PATTERN = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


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


def _service_tokens(entry: RepoEntry) -> frozenset[str]:
    """Service plus alias tokens via camel split, lowercased, unstemmed."""
    tokens: set[str] = set()
    for label in (*entry.service_names, *entry.aliases):
        tokens.update(_split_camel(label))
    return frozenset(tokens)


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


def _name_matches(
    request: RoutingRequest, entry: RepoEntry, stop: frozenset[str] = frozenset()
) -> list[str]:
    """Query tokens hitting service names. Empty query abstains."""
    if not request.query.strip():
        return []
    query = _tokens(request.query) - stop
    entry_tokens = _service_tokens(entry) - stop
    entry_stems = {_stem(token) for token in entry_tokens}
    return sorted({token for token in query if _stem(token) in entry_stems})


def rank_services(request: RoutingRequest, inventory: tuple[RepoEntry, ...]) -> RoutingResult:
    """Rank inventory entries by fired signals. Ties break on repo_root."""
    token_sets = [_service_tokens(entry) for entry in inventory]
    doc_freq: dict[str, int] = {}
    for tokens in token_sets:
        for token in tokens:
            doc_freq[token] = doc_freq.get(token, 0) + 1
    threshold = max(1, len(inventory) // 2)
    stop = frozenset(tok for tok, count in doc_freq.items() if count > threshold)
    scored: list[tuple[int, list[str], RepoEntry]] = []
    for entry in inventory:
        score = 0
        reasons: list[str] = []
        ref_hits = _reference_matches(request, entry)
        if ref_hits:
            score += _REF_WEIGHT
            reasons.append(f"ref:{','.join(ref_hits)}")
        name_hits = _name_matches(request, entry, stop)
        if name_hits:
            score += _NAME_WEIGHT
            reasons.append(f"name:{','.join(name_hits)}")
        if ref_hits and request.kind.strip().casefold() == "lookup":
            score += _KIND_WEIGHT
            reasons.append("kind:lookup")
        if score > 0:
            scored.append((score, reasons, entry))
    scored.sort(key=lambda item: (-item[0], item[2].repo_root))
    hints: list[ScopeHint] = []
    for position, (_, reasons, entry) in enumerate(scored, start=1):
        for datasource_id in sorted(set(entry.datasource_ids)):
            hints.append(
                ScopeHint(
                    datasource_id=datasource_id,
                    rank=position,
                    reason=" + ".join(reasons),
                )
            )
    return RoutingResult(tenant_id=request.tenant_id, hints=tuple(hints))


__all__ = ["rank_services"]
