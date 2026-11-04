"""Deterministic service ranking. Pure: same request plus inventory, same ranking."""

from __future__ import annotations

import re

from inquest.routing.model import RepoEntry, RoutingRequest, RoutingResult, ScopeHint

_REF_WEIGHT = 100
_NAME_WEIGHT = 10
_KIND_WEIGHT = 1

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> frozenset[str]:
    """Casefolded alphanumeric tokens. No stemming, no stopwords."""
    return frozenset(_TOKEN_PATTERN.findall(text.lower()))


def _ref_head(value: str) -> str:
    """Head token of a reference value. table:pk grounds on the table."""
    return value.split(":", 1)[0].strip().casefold()


def _service_tokens(entry: RepoEntry) -> frozenset[str]:
    """Name tokens across hosted services. checkout-service yields checkout."""
    names: set[str] = set()
    for service in entry.service_names:
        names.update(_tokens(service))
    return frozenset(names)


def _reference_matches(request: RoutingRequest, entry: RepoEntry) -> list[str]:
    """Owned nouns hit by frame references. Investigation refs never match."""
    owned = {_token for noun in entry.owns for _token in _tokens(noun)}
    hits: list[str] = []
    for ref in request.references:
        if ref.kind.casefold() == "investigation":
            continue
        head = _ref_head(ref.value)
        if head and head in owned:
            hits.append(head)
    return sorted(set(hits))


def _name_matches(request: RoutingRequest, entry: RepoEntry) -> list[str]:
    """Query tokens hitting service names. Empty query abstains."""
    if not request.query.strip():
        return []
    overlap = sorted(_tokens(request.query) & _service_tokens(entry))
    return overlap


def rank_services(request: RoutingRequest, inventory: tuple[RepoEntry, ...]) -> RoutingResult:
    """Rank inventory entries by fired signals. Ties break on repo_root."""
    scored: list[tuple[int, list[str], RepoEntry]] = []
    for entry in inventory:
        score = 0
        reasons: list[str] = []
        ref_hits = _reference_matches(request, entry)
        if ref_hits:
            score += _REF_WEIGHT
            reasons.append(f"ref:{','.join(ref_hits)}")
        name_hits = _name_matches(request, entry)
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
