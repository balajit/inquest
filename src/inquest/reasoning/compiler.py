"""Deterministic context compilation. Order in, sections out, no model.

The compiler never scores relevance: groups keep first-appearance order
(inherited from the gateway's selector-ordered interleave), merges collapse
one table seen through several families, and every missed family becomes an
explicit absence section so no gap reads as "nothing found".
"""

from __future__ import annotations

from inquest.evidence.model import EvidenceRow, EvidenceSource
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.reasoning.model import (
    CompiledContext,
    CompileRequest,
    ContextSection,
)

logger = get_logger(__name__)

_TABLE_FAMILIES = frozenset({EvidenceSource.TABLE, EvidenceSource.CATALOG, EvidenceSource.ROW})

_MAX_EXCERPT_CHARS = 2000
_MAX_PROFILE_CHARS = 500


def _merge_key(row: EvidenceRow) -> tuple[str, str]:
    """Group key per row. Table families merge on table; others on exact ref."""
    if row.source in _TABLE_FAMILIES:
        return (row.datasource_id, row.ref.split(":")[0].casefold())
    return (row.datasource_id, row.ref)


def _source_tag(row: EvidenceRow) -> str:
    """One contributing source. Stable, parse-free, joinable only at render."""
    return f"{row.source.value}:{row.datasource_id}:{row.ref}"


def _profile_section(request: CompileRequest) -> ContextSection:
    """Orientation first: tenant scope, never citable, identifiers only."""
    subjects = ",".join(sorted({s.datasource_id for s in request.profile.subjects}))
    excerpt = (
        f"name={request.profile.name} subjects={subjects or '-'} "
        f"exclusions={len(request.profile.exclusions)} revision={request.profile.revision}"
    )
    return ContextSection(
        label="profile",
        provenance=f"profile:{request.tenant_id}",
        citable=False,
        excerpt=excerpt[:_MAX_PROFILE_CHARS],
    )


def compile_context(request: CompileRequest) -> CompiledContext:
    """Compile one turn's context. Pure function of the request."""
    groups: dict[tuple[str, str], list[EvidenceRow]] = {}
    order: list[tuple[str, str]] = []
    for row in request.evidence.entries:
        key = _merge_key(row)
        if key not in groups:
            groups[key] = []
            order.append(key)
        present = {(r.source, r.datasource_id, r.ref, r.snippet) for r in groups[key]}
        if (row.source, row.datasource_id, row.ref, row.snippet) not in present:
            groups[key].append(row)
    head = [_profile_section(request)]
    if request.agenda or request.focus_terms:
        plan_lines = [f"focus: {', '.join(request.focus_terms)}" if request.focus_terms else ""]
        plan_lines.extend(
            f"- {item.item}"
            + (f" (for {', '.join(item.for_hypotheses)})" if item.for_hypotheses else "")
            for item in request.agenda
        )
        head.append(
            ContextSection(
                label="planner",
                provenance=f"planner:{request.tenant_id}",
                citable=False,
                excerpt="\n".join(line for line in plan_lines if line)[:_MAX_EXCERPT_CHARS],
            )
        )
    evidence: list[ContextSection] = []
    for key in order:
        rows = groups[key]
        first = rows[0]
        excerpts = [row.snippet for row in rows if row.snippet]
        excerpt = "\n---\n".join(excerpts)[:_MAX_EXCERPT_CHARS]
        label = first.ref
        tags = tuple(dict.fromkeys(_source_tag(row) for row in rows))
        evidence.append(
            ContextSection(
                label=label,
                provenance=_source_tag(first),
                citable=True,
                ref=first.ref,
                excerpt=excerpt,
                merged=tags if len(rows) > 1 else (),
            )
        )
    truncated = len(evidence) > request.limit
    tail = evidence[: request.limit]
    for hypothesis in request.working:
        linked = sorted(
            {item.item for item in request.agenda if hypothesis.id in item.for_hypotheses}
        )
        excerpt = (
            f"{hypothesis.statement} "
            f"[confidence={hypothesis.confidence.value} status={hypothesis.status.value}]"
            + (f" agenda: {'; '.join(linked)}" if linked else "")
        )
        tail.append(
            ContextSection(
                label=hypothesis.id,
                provenance=f"working:{hypothesis.id}",
                citable=False,
                excerpt=excerpt[:_MAX_EXCERPT_CHARS],
            )
        )
    kept = [*head, *tail]
    absences = tuple(
        ContextSection(
            label=f"absence:{miss.source.value}",
            provenance=f"{miss.source.value}:{miss.datasource_id or '-'}",
            citable=False,
            excerpt=(
                f"{miss.reason}:{miss.grant_reason.value}"
                if miss.grant_reason is not None
                else miss.reason.value
            ),
        )
        for miss in request.evidence.misses
    )
    return CompiledContext(
        tenant_id=request.tenant_id,
        frame_id=request.frame_id,
        frame_version=request.frame_version,
        sections=tuple(kept),
        absences=absences,
        truncated=truncated,
    )


class ContextCompilerService:
    """Compiler port over the pure function. Failures are bugs, never misses."""

    @traced("reasoning.compile")
    @timed("reasoning.compile")
    async def compile(self, request: CompileRequest) -> CompiledContext:
        """Compile bounded, ordered, provenance-labeled sections."""
        logger.debug(
            "reasoning compile requested tenant_id=%s frame_id=%s rows=%d limit=%d",
            request.tenant_id,
            request.frame_id,
            len(request.evidence.entries),
            request.limit,
        )
        result = compile_context(request)
        logger.info(
            "reasoning compile completed tenant_id=%s sections=%d absences=%d truncated=%s",
            request.tenant_id,
            len(result.sections),
            len(result.absences),
            result.truncated,
        )
        return result


__all__ = ["ContextCompilerService", "compile_context"]
