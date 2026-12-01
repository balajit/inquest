"""Routing prompt. Deterministic rendering; the model judges, never invents scope."""

from __future__ import annotations

from collections.abc import Mapping

from inquest.foundation.llm.core.model import ChatMessage, ChatRole, LlmTool
from inquest.routing.evidence import TableEvidence, evidence_for_table
from inquest.routing.model import LiveDataRead, RepoEntry, RoutingRequest

SYSTEM_PROMPT = (
    "Rank repos to investigate first. You may call the read-only graph tools "
    "to inspect the inventory before submitting. Call submit_repo_ranking exactly once "
    "as the only terminal action. Empty and unavailable tool results are different: "
    "empty means the read succeeded with no rows; unavailable means the read "
    "could not be completed. Route-map tools (services.list, routes.by_path, "
    "routes.neighbors) carry a status field with that same distinction: "
    "available_with_data or available_empty mean the route map was read; "
    "unavailable, not_configured, or stale_revision mean it was not. Never treat "
    "an unavailable, not_configured, or stale_revision status as proof that a "
    "service or dependency does not exist. "
    "Submit at most 3 {repo_root,reason} ordered best first. "
    "1 OWNS: owner of the table, queue, or API wins. "
    "2 WORKFLOW plus SUMMARY plus PATH: handler of the query workflow outranks name matches. "
    "3 NAMED SERVICE wins. "
    "No signal gives []. Use only inventory repo_roots."
)

SUBMIT_TOOL = LlmTool(
    name="submit_repo_ranking",
    description="Submit up to 3 ranked starting repos with reasons.",
    parameters={
        "type": "object",
        "properties": {
            "hints": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "repo_root": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["repo_root", "reason"],
                },
            }
        },
        "required": ["hints"],
    },
)


def routing_tools() -> tuple[LlmTool, ...]:
    """Tool set the router offers. Terminal submit only; graph reads follow."""
    return (SUBMIT_TOOL,)


_MAX_PATHS_PER_LINE = 8
"""Bounded path surface per inventory line. Counts, never full route tables."""

_MAX_CHARS_PER_REPO = 396
"""Per-repo budget: 99 tokens at chars/4, so the whole prompt stays under 100*(n+2)."""

_MAX_QUERY_CHARS = 200
"""Query header budget: 50 tokens, leaving headroom for tenant, kind, references."""

_MAX_REFERENCES_CHARS = 120
"""References header budget: 30 tokens."""


def estimate_tokens(text: str) -> int:
    """Estimate tokens as chars/4. Single place for the budget math."""
    return len(text) // 4


def _render_paths(entry: RepoEntry) -> str:
    """Bounded exposed-path surface for one inventory line."""
    if not entry.exposed_paths:
        return "none"
    shown = ",".join(entry.exposed_paths[:_MAX_PATHS_PER_LINE])
    if len(entry.exposed_paths) > _MAX_PATHS_PER_LINE:
        return f"{shown},..."
    return shown


def _truncate_tail(text: str, max_chars: int) -> str:
    """Truncate a tail field to max_chars, keeping headroom for the ellipsis."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3] + "..."


def render_repo_line(entry: RepoEntry) -> str:
    """Render one inventory line within the per-repo char budget.

    Protected head (repo_root, kind, services, provides, owns, summary head)
    is never dropped by priority order; overruns shrink workflows first,
    then responsibilities, then paths, then the summary tail last. kind and
    provides are identity, never descriptive prose: a long summary or
    workflow text can never truncate them away. Aliases never enter the
    prompt.
    """
    provides_part = f" provides={','.join(entry.provides)}" if entry.provides else ""
    head = (
        f"- repo={entry.repo_root} "
        f"kind={entry.kind} "
        f"services={','.join(entry.service_names)}"
        f"{provides_part} "
        f"owns={','.join(entry.owns) or 'none'} "
        f"summary={entry.summary.strip() or 'none'}"
    )
    if len(head) > _MAX_CHARS_PER_REPO:
        return _truncate_tail(head, _MAX_CHARS_PER_REPO)
    remaining = _MAX_CHARS_PER_REPO - len(head)
    paths = _render_paths(entry)
    responsibilities = entry.responsibilities.strip()
    workflows = entry.workflows.strip()
    tail_parts: list[str] = []
    if responsibilities:
        tail_parts.append(f" responsibilities={responsibilities}")
    if workflows:
        tail_parts.append(f" workflows={workflows}")
    tail_parts.append(f" paths={paths}")
    tail = "".join(tail_parts)
    if len(tail) <= remaining:
        return head + tail
    # Truncation priority: workflows first, then responsibilities, then paths.
    budget = remaining
    paths_part = f" paths={paths}"
    resp_part = f" responsibilities={responsibilities}" if responsibilities else ""
    work_part = f" workflows={workflows}" if workflows else ""
    if len(paths_part) > budget:
        return head + _truncate_tail(paths_part, budget)
    budget -= len(paths_part)
    if len(resp_part) > budget:
        return head + _truncate_tail(resp_part, budget) + paths_part
    budget -= len(resp_part)
    return head + _truncate_tail(work_part, budget) + resp_part + paths_part


def _evidence_meta(
    entry: RepoEntry,
    evidence: Mapping[str, Mapping[str, TableEvidence]] | None,
) -> str:
    """Bounded meta counts for one repo's owns. Empty when nothing evidenced."""
    if not evidence or not entry.owns or not entry.datasource_ids:
        return ""
    rows = guarded = refused = 0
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
                refused += 1
            elif found.outcome in ("guarded", "timeout"):
                guarded += 1
            elif found.row_count is not None and found.row_count > 0:
                rows += 1
    parts: list[str] = []
    if rows:
        parts.append(f"rows:{rows}")
    if guarded:
        parts.append(f"guarded:{guarded}")
    if refused:
        parts.append(f"refused:{refused}")
    return f" meta={','.join(parts)}" if parts else ""


def render_routing_prompt(
    request: RoutingRequest,
    inventory: tuple[RepoEntry, ...],
    evidence: Mapping[str, Mapping[str, TableEvidence]] | None = None,
    availability: Mapping[str, LiveDataRead] | None = None,
) -> tuple[ChatMessage, ChatMessage]:
    """Build the system plus user messages for one routing ask. Pure and golden-tested.

    Per-repo lines stay within 100 tokens; the whole prompt stays under
    100 tokens times (repo count plus 2) estimated as chars/4.
    Evidence meta appends bounded counts only, never identifiers.
    """
    availability_line = ""
    if availability:
        availability_line = "\nlive-data: " + ", ".join(
            _availability_text(key, value) for key, value in sorted(availability.items())
        )
    system = ChatMessage(role=ChatRole.SYSTEM, content=SYSTEM_PROMPT + availability_line)
    query = _truncate_tail(request.query.strip(), _MAX_QUERY_CHARS) or "none"
    references = "; ".join(f"{ref.kind}:{ref.value}" for ref in request.references)
    references = _truncate_tail(references, _MAX_REFERENCES_CHARS) or "none"
    lines = [
        f"tenant: {request.tenant_id}",
        f"kind: {request.kind or 'unknown'}",
        f"query: {query}",
        f"references: {references}",
        "inventory:",
    ]
    for entry in inventory:
        line = render_repo_line(entry)
        meta = _evidence_meta(entry, evidence)
        if meta and len(line) + len(meta) <= _MAX_CHARS_PER_REPO:
            line += meta
        lines.append(line)
    user = ChatMessage(role=ChatRole.USER, content="\n".join(lines))
    return system, user


def _availability_text(key: str, value: LiveDataRead) -> str:
    """Render bounded source status and fallback freshness for the model."""
    suffix = ""
    if value.provenance:
        suffix += f" provenance={value.provenance}"
    if value.age_seconds is not None:
        suffix += f" age_s={value.age_seconds}"
    if value.detail:
        suffix += f" detail={value.detail}"
    return f"{key}={value.status}{suffix}"


__all__ = [
    "SUBMIT_TOOL",
    "SYSTEM_PROMPT",
    "estimate_tokens",
    "render_repo_line",
    "render_routing_prompt",
    "routing_tools",
]
