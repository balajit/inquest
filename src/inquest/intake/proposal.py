"""Offline vocabulary proposals. Pure scan over a checkout, human approves.

Derivation proposes; nothing here writes a profile, a snapshot, or a frame.
The proposal JSON is operator material: review it, copy approved terms into
the profile's vocabulary block, advance the profile revision, and put it
through the existing profile path. Unapproved proposals change nothing.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.intake.vocabulary import VocabularyTerm, normalize_identifier

_ID_HINT_RE = re.compile(r"(id|nbr|number|key|uuid|guid|ref|code|num)$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SKIP_DIRS = frozenset({".git", "node_modules", "dist", "build", "__pycache__", ".venv", "vendor"})
_GENERATED_MARKERS = ("generated", "pb2", ".min.", ".d.ts")
_SOURCE_EXTS = frozenset({".py", ".java", ".ts", ".tsx", ".js", ".go", ".sql"})


class VocabularyProposal(BaseModel):
    """Derivation output. A human approves it into the profile or it dies."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Tenant the proposal is for.")
    app_name: str = Field(min_length=1, description="Checkout the scan walked.")
    run_id: str = Field(min_length=1, description="Derivation run identity.")
    terms: tuple[VocabularyTerm, ...] = Field(default=(), description="Proposed terms.")


def derive_checkout_terms(
    checkout: Path,
    *,
    tenant_id: str,
    app_name: str,
    run_id: str,
    min_files: int = 2,
    min_score: float = 1.0,
) -> VocabularyProposal:
    """Walk the checkout, cluster ID-shaped identifiers, propose canonical terms."""
    occurrences: dict[str, dict[str, int]] = {}
    for path in sorted(checkout.rglob("*")):
        if not path.is_file() or path.suffix not in _SOURCE_EXTS:
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(checkout).as_posix()
        if any(marker in rel for marker in _GENERATED_MARKERS):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for token in _TOKEN_RE.findall(text):
            if len(token) > 3 and _ID_HINT_RE.search(token):
                occurrences.setdefault(token, {}).setdefault(rel, 0)
                occurrences[token][rel] += 1
    clusters: dict[str, list[str]] = {}
    for token in occurrences:
        clusters.setdefault(normalize_identifier(token), []).append(token)
    terms: list[VocabularyTerm] = []
    for canonical in sorted(clusters):
        aliases = sorted(set(clusters[canonical]))
        files = sorted({path for alias in aliases for path in occurrences[alias]})
        if len(files) < min_files:
            continue
        total = sum(occurrences[alias][path] for alias in aliases for path in occurrences[alias])
        score = len(files) * math.log1p(total)
        if score < min_score:
            continue
        provenance = f"{run_id} {','.join(files[:5])}"[:512]
        terms.append(VocabularyTerm(name=canonical, aliases=tuple(aliases), provenance=provenance))
    return VocabularyProposal(
        tenant_id=tenant_id, app_name=app_name, run_id=run_id, terms=tuple(terms)
    )


__all__ = ["VocabularyProposal", "derive_checkout_terms"]
