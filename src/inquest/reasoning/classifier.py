"""Deterministic triage classifier. Strategy table over compiled context, no I/O.

Seven strategies evaluate in a fixed published order; each returns cause
hits or passes. The first hit is the primary, later hits are ranked
alternates with causes deduplicated, and no match yields `unknown` with
explicit next probes. The classifier fetches nothing: the loop supplies the
compiled context, the predicate-replay record, and the config diff.

Heuristic-tier strategies (session, cache, rule-content, env) match word
conjunctions over citable non-config excerpts. Markers are deliberately
narrow and documented per strategy; a marker change is a golden change,
reviewed not rubber-stamped. Structural signals (config flips by ref
suffix, staleness by miss marker, runtime by miss reason) never sniff text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from inquest.evidence.model import EvidenceResult, EvidenceSource, MissReasonCode
from inquest.reasoning.model import (
    AlternateCause,
    ClassificationResult,
    CompiledContext,
    ContextSection,
    FaultCause,
    ReplayRecord,
)
from inquest.runtime.config_store import ConfigDiff

_MAX_FACTS_PER_HIT = 10
_MAX_RENDER_CHARS = 500

_NON_CONFIG_FAMILIES = frozenset({"code", "table", "catalog", "log", "row"})

_RUNTIME_MISS_REASONS = frozenset({"timeout", "auth_failed", "unavailable", "rate_limited"})

_ORACLE_ERROR_MARKERS = ("does not exist", "ora-")


@dataclass(frozen=True)
class CauseHit:
    """One strategy match. Internal; classify converts hits to the result shape."""

    cause: FaultCause
    fact_ids: tuple[str, ...]


def _words(text: str) -> set[str]:
    """Lowercase alphanumeric words. Word boundaries beat substrings."""
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def _starts_with(words: set[str], prefix: str) -> bool:
    """Any word with the prefix. Covers inflections without stemming."""
    return any(word.startswith(prefix) for word in words)


def _citable_refs(compiled: CompiledContext) -> set[str]:
    """Every ref the turn pulled: section refs plus merged members.

    Merged member rows contributed excerpts to their group, so citing them is
    as honest as citing the anchor. Tags are loop-constructed
    "family:datasource:ref"; malformed tags are skipped, never trusted.
    """
    allowed: set[str] = set()
    for section in compiled.sections:
        if not section.citable:
            continue
        if section.ref:
            allowed.add(section.ref)
        for tag in section.merged:
            parts = tag.split(":", 2)
            if len(parts) == 3 and parts[2]:
                allowed.add(parts[2])
    return allowed


def _section_families(section: ContextSection) -> set[str]:
    """Families contributing to a section, parsed from source tags, never guessed."""
    families: set[str] = set()
    for tag in (section.provenance, *section.merged):
        family = tag.split(":", 1)[0]
        if family:
            families.add(family)
    return families


def _citable_sections(compiled: CompiledContext) -> list[ContextSection]:
    """Evidence sections the classifier may cite. Orientation never cites."""
    return [section for section in compiled.sections if section.citable]


def _heuristic_sections(compiled: CompiledContext) -> list[tuple[ContextSection, set[str]]]:
    """Citable non-config sections with their word sets. Config speaks via diffs."""
    scoped = []
    for section in _citable_sections(compiled):
        if not _section_families(section) & _NON_CONFIG_FAMILIES:
            continue
        scoped.append((section, _words(section.excerpt)))
    return scoped


def _match_session_wiring(compiled: CompiledContext) -> list[CauseHit]:
    """Request identifiers null across service hops, or a count drop between hops."""
    hits: list[CauseHit] = []
    for section, words in _heuristic_sections(compiled):
        matched = ("session" in words and bool(words & {"null", "missing", "absent"})) or (
            "hop" in words and "drop" in words
        )
        if matched and section.ref:
            hits.append(CauseHit(FaultCause.SESSION, (section.ref,)))
    return hits[:_MAX_FACTS_PER_HIT]


def _match_cache_heuristic(compiled: CompiledContext) -> list[CauseHit]:
    """Cache hit whose payload predates the incident state."""
    hits: list[CauseHit] = []
    for section, words in _heuristic_sections(compiled):
        if "cache" in words and bool(words & {"stale", "expired", "invalid"}) and section.ref:
            hits.append(CauseHit(FaultCause.CACHE, (section.ref,)))
    return hits[:_MAX_FACTS_PER_HIT]


def _config_refs(compiled: CompiledContext) -> dict[str, str]:
    """Config key suffix to citing row ref, over citable config rows only."""
    refs: dict[str, str] = {}
    for section in _citable_sections(compiled):
        if "config" not in _section_families(section) or not section.ref:
            continue
        key = section.ref.rsplit(":", 1)[-1]
        refs.setdefault(key, section.ref)
    return refs


def _match_config_diff_hit(
    compiled: CompiledContext, config_diff: ConfigDiff | None
) -> list[CauseHit]:
    """Config diff flips on keys referenced by citable compiled rows."""
    if config_diff is None:
        return []
    refs = _config_refs(compiled)
    hits = [
        CauseHit(FaultCause.CONFIG, (refs[flip.key],))
        for flip in config_diff.flips
        if flip.key in refs
    ]
    return hits[:_MAX_FACTS_PER_HIT]


def _match_oracle_predicate_fail(compiled: CompiledContext, replay: ReplayRecord) -> list[CauseHit]:
    """Predicate error carriers in replay rows. Staleness never yields data.

    Only refs also present in the compiled context cite: a replay row the
    compiler never saw cites nothing. A partial pull suppresses every DATA
    hit at classify time: currency unproven means no confident data cause
    rides those rows.
    """
    citable = _citable_refs(compiled)
    hits: list[CauseHit] = []
    for row in replay.rows:
        if row.ref not in citable:
            continue
        snippet = row.snippet.casefold()
        if any(marker in snippet for marker in _ORACLE_ERROR_MARKERS):
            hits.append(CauseHit(FaultCause.DATA, (row.ref,)))
    return hits[:_MAX_FACTS_PER_HIT]


def _match_rule_content_heuristic(compiled: CompiledContext) -> list[CauseHit]:
    """Rules-engine suppression hit, or an empty content list with engine messages."""
    hits: list[CauseHit] = []
    for section, words in _heuristic_sections(compiled):
        matched = _starts_with(words, "suppress") or (
            "content" in words and bool(words & {"empty", "no", "missing"})
        )
        if matched and section.ref:
            hits.append(CauseHit(FaultCause.RULE, (section.ref,)))
    return hits[:_MAX_FACTS_PER_HIT]


def _absence_reason(absence: ContextSection) -> tuple[str, str]:
    """(family, reason) from an absence section. Labels are absence:<family>."""
    family = absence.label.split(":", 1)[-1] if ":" in absence.label else absence.label
    return family, absence.excerpt


def _match_runtime_health(compiled: CompiledContext) -> list[CauseHit]:
    """Auth, timeout, breaker, or pressure signals in absence reasons. Structural.

    Absence reasons cite no row: the signal is the family's own miss marker,
    so runtime hits carry no fact ids rather than inventing a row ref.
    """
    hits: list[CauseHit] = []
    for absence in compiled.absences:
        _family, reason = _absence_reason(absence)
        if (
            reason in _RUNTIME_MISS_REASONS
            or reason == MissReasonCode.UNGRANTED.value
            or reason.startswith(f"{MissReasonCode.UNGRANTED.value}:")
        ):
            hits.append(CauseHit(FaultCause.RUNTIME, ()))
    return hits[:_MAX_FACTS_PER_HIT]


def _match_env_scope_miss(compiled: CompiledContext) -> list[CauseHit]:
    """Hierarchy parent-walk miss, or a scope medium outside the compiled set."""
    hits: list[CauseHit] = []
    for section, words in _heuristic_sections(compiled):
        matched = ("parent" in words and bool(words & {"miss", "walk", "missing"})) or (
            "medium" in words and bool(words & {"mismatch", "outside", "invalid", "unknown"})
        )
        if matched and section.ref:
            hits.append(CauseHit(FaultCause.ENV, (section.ref,)))
    return hits[:_MAX_FACTS_PER_HIT]


def _flashback_probe(replay: ReplayRecord) -> str:
    """Next probe for stale rows. Names the refs, never the incident time."""
    refs = sorted({row.ref for row in replay.rows})
    return f"flashback replay for {', '.join(refs) if refs else 'row pulls'}"


def _probes_for(
    compiled: CompiledContext,
    config_diff: ConfigDiff | None,
) -> list[str]:
    """Next probes in fixed order: family pulls, then golden approval."""
    probes: list[str] = []
    for absence in compiled.absences:
        family, reason = _absence_reason(absence)
        if reason == MissReasonCode.EMPTY.value:
            probes.append(f"pull {family} evidence")
        elif reason == MissReasonCode.UNCONFIGURED.value:
            probes.append(f"configure {family} pull")
    config_rows = [s for s in _citable_sections(compiled) if "config" in _section_families(s)]
    if config_rows and config_diff is None:
        parts = config_rows[0].provenance.split(":")
        scope = parts[1] if len(parts) > 1 and parts[1] else "scope"
        probes.append(f"approve a golden for {scope}")
    return probes


def classify(
    compiled: CompiledContext,
    replay: ReplayRecord,
    config_diff: ConfigDiff | None,
) -> ClassificationResult:
    """Deterministic cause classification. Pure function; never raises."""
    unknowns: list[str] = []
    if replay.partial:
        unknowns.append(_flashback_probe(replay))
    ordered: list[CauseHit] = [
        *_match_session_wiring(compiled),
        *_match_cache_heuristic(compiled),
        *_match_config_diff_hit(compiled, config_diff),
        *_match_oracle_predicate_fail(compiled, replay),
        *_match_rule_content_heuristic(compiled),
        *_match_runtime_health(compiled),
        *_match_env_scope_miss(compiled),
    ]
    if replay.partial:
        ordered = [hit for hit in ordered if hit.cause is not FaultCause.DATA]
    seen: set[FaultCause] = set()
    ranked: list[CauseHit] = []
    for hit in ordered:
        if hit.cause in seen:
            continue
        seen.add(hit.cause)
        ranked.append(hit)
    if not ranked:
        probes = _probes_for(compiled, config_diff)
        if not probes:
            probes = ["pull evidence"]
        return ClassificationResult(
            primary=FaultCause.UNKNOWN,
            unknowns=tuple(unknowns + probes),
        )
    primary, *rest = ranked
    return ClassificationResult(
        primary=primary.cause,
        primary_facts=primary.fact_ids,
        alternates=tuple(AlternateCause(cause=hit.cause, fact_ids=hit.fact_ids) for hit in rest),
        unknowns=tuple(unknowns),
    )


def build_replay_record(evidence: EvidenceResult) -> ReplayRecord:
    """Predicate-replay record from one evidence pull. ROW family only, pure."""
    rows = tuple(row for row in evidence.entries if row.source is EvidenceSource.ROW)
    misses = tuple(miss for miss in evidence.misses if miss.source is EvidenceSource.ROW)
    return ReplayRecord(
        rows=rows,
        misses=misses,
        partial=any(miss.reason is MissReasonCode.PARTIAL for miss in misses),
    )


def render_classification(result: ClassificationResult) -> str:
    """One planner-section line. Refs and causes only, never values or secrets."""
    parts = [f"primary={result.primary.value}"]
    if result.primary_facts:
        parts.append(f"facts={','.join(result.primary_facts)}")
    if result.alternates:
        parts.append(
            "alternates="
            + ";".join(f"{alt.cause.value}:{','.join(alt.fact_ids)}" for alt in result.alternates)
        )
    if result.unknowns:
        parts.append(f"probes={';'.join(result.unknowns)}")
    return f"classification: {' '.join(parts)}"[:_MAX_RENDER_CHARS]


def attach_classification(
    compiled: CompiledContext, result: ClassificationResult, tenant_id: str
) -> CompiledContext:
    """Append the classification rendering to the planner section, non-citable.

    Creates the planner section when the agenda left none: the classifier
    orients the model, same as the profile section, and never cites.
    """
    line = render_classification(result)
    for index, section in enumerate(compiled.sections):
        if section.label == "planner":
            updated = section.model_copy(update={"excerpt": section.excerpt + "\n" + line})
            return compiled.model_copy(
                update={
                    "sections": (
                        *compiled.sections[:index],
                        updated,
                        *compiled.sections[index + 1 :],
                    )
                }
            )
    planner = ContextSection(
        label="planner",
        provenance=f"planner:{tenant_id}",
        citable=False,
        excerpt=line,
    )
    return compiled.model_copy(update={"sections": (*compiled.sections, planner)})


__all__ = [
    "CauseHit",
    "attach_classification",
    "build_replay_record",
    "classify",
    "render_classification",
]
