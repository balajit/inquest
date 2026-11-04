"""Deterministic hit ranking. Tier buckets first, BM25 within a tier.

Lexical overlap alone misorders code results: one shared token in a path can
outrank the file that actually answers the query. Tiers fix the coarse order
--- exact filename match, then path mention, then definition line, then body
--- BM25 orders within a tier, and the path breaks the remaining ties, so the
order is a pure function of the inputs.

One hit arrives per file, so no per-file cap is needed; the limit applies
after ranking, and the score floor trims weak tails.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class HitSignal:
    """One candidate file's ranking inputs. No code text needed."""

    rel: str
    stem: str
    name: str
    match_line: str
    terms: tuple[str, ...] = field(default_factory=tuple)
    bm25_score: float = 0.0


def assign_tier(signal: HitSignal) -> int:
    """Bucket a hit: 0 exact filename, 1 path hit, 2 definition, 3 body.

    Tier 0 fires only when the query's lead content term exactly equals the
    filename stem or name --- a single shared token elsewhere earns tier 1.
    """
    lead = signal.terms[0] if signal.terms else ""
    if lead and (lead == signal.stem.lower() or lead == signal.name.lower()):
        return 0
    if any(term in signal.rel.lower() for term in signal.terms):
        return 1
    stripped = signal.match_line.strip()
    if stripped.startswith(("def ", "class ", "async def ")) and any(
        term in signal.match_line for term in signal.terms
    ):
        return 2
    return 3


def rank_hits(
    signals: list[HitSignal], *, min_score_fraction: float = 0.0, limit: int = 20
) -> list[int]:
    """Order signal indices best-first: tier, BM25 desc, path, input order.

    Drops hits below ``min_score_fraction`` of the best score, then keeps the
    first ``limit``. Pure function of inputs.
    """
    if not signals or limit < 1:
        return []
    ordered = sorted(
        range(len(signals)),
        key=lambda i: (
            assign_tier(signals[i]),
            -signals[i].bm25_score,
            signals[i].rel,
            i,
        ),
    )
    ceiling = max(signal.bm25_score for signal in signals)
    floor = ceiling * min_score_fraction if min_score_fraction > 0 else 0.0
    kept = [i for i in ordered if signals[i].bm25_score >= floor]
    return kept[:limit]
