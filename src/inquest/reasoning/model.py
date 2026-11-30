"""Reasoning value types and ports. Requests in, turns out, never shared.

The agent drives the investigation; the loop, evidence, and memory exist to
serve its turns. A second, secondary path ascertains how much of the agent's
output can be proved: every draft claim cites only banked rows, orientation
context is flagged non-citable, and misses are explicit absence. Verification
itself (certificates, forensics) lives downstream; this layer emits claims
structured for it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.evidence.model import EvidenceResult, EvidenceRow, EvidenceSource, MissedSource
from inquest.profiles.model import TenantProfile
from inquest.routing.model import RepoHint, RoutingReference, ScopeHint


class AgentAction(StrEnum):
    """Closed agent-action vocabulary. The loop executes these through ports."""

    PULL_EVIDENCE = "pull_evidence"
    WRITE_MEMORY = "write_memory"
    DRAFT_CLAIM = "draft_claim"
    ABSTAIN = "abstain"


class ProvabilityStatus(StrEnum):
    """How much of a draft claim the cited rows prove. Accounted every turn."""

    CITED = "cited"
    PARTIAL = "partial"
    UNCITED = "uncited"


class VerificationVerdict(StrEnum):
    """Claim-verification vocabulary. Owned by the downstream proof path."""

    VERIFIED = "verified"
    REFUTED = "refuted"
    UNVERIFIABLE = "unverifiable"


class HypothesisConfidence(StrEnum):
    """Closed confidence vocabulary. The loop normalizes agent expressions to it."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class HypothesisStatus(StrEnum):
    """Closed lifecycle vocabulary for one working hypothesis."""

    OPEN = "open"
    SUPPORTED = "supported"
    REFUTED = "refuted"
    SUPERSEDED = "superseded"


class ProviderMessage(BaseModel):
    """One prompt message. Roles are closed; content is opaque to the loop."""

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"] = Field(description="Message role.")
    content: str = Field(min_length=1, description="Message text.")


class ProviderPrompt(BaseModel):
    """One model call. Tenant attribution rides along for logging scope."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    messages: tuple[ProviderMessage, ...] = Field(
        min_length=1, description="Prompt messages in order."
    )
    max_tokens: int = Field(default=1024, ge=1, description="Completion ceiling.")
    stop: tuple[str, ...] = Field(default=(), description="Stop sequences.")


class ProviderCompletion(BaseModel):
    """One model answer. Content is opaque; cost accounting is not."""

    model_config = ConfigDict(frozen=True)

    content: str = Field(description="Completion text, possibly empty on stop.")
    tokens_used: int = Field(default=0, ge=0, description="Tokens billed for the call.")
    stop_reason: str = Field(default="", description="Provider stop reason.")
    provider: str = Field(default="", description="Adapter name that answered.")


class CompileRequest(BaseModel):
    """Compile one turn's context. References in, shapes resolved inside."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    frame_id: str = Field(min_length=1, description="Pre-reasoning frame, C08-owned.")
    frame_version: str = Field(min_length=1, description="Frozen frame pin.")
    evidence: EvidenceResult = Field(description="Fanned-out rows plus misses.")
    profile: TenantProfile = Field(description="Pinned tenant scope.")
    working: tuple[WorkingHypothesis, ...] = Field(
        default=(), description="Agent judgment, compiled as orientation."
    )
    agenda: tuple[AgendaItem, ...] = Field(
        default=(), description="Planner agenda, joined to hypotheses at compile."
    )
    focus_terms: tuple[str, ...] = Field(
        default=(), description="Narrowed query terms, rendered with the plan."
    )
    limit: int = Field(default=50, ge=1, description="Max sections kept.")


class WorkingHypothesis(BaseModel):
    """One agent-owned hypothesis. Full-replace sets under validation."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable id within the run.")
    statement: str = Field(min_length=1, description="Hypothesis text.")
    confidence: HypothesisConfidence = Field(description="Normalized confidence.")
    confidence_raw: str = Field(default="", description="Agent's literal expression.")
    citations: tuple[ClaimCitation, ...] = Field(default=(), description="Banked rows only.")
    status: HypothesisStatus = Field(default=HypothesisStatus.OPEN)
    superseded_by: str = Field(default="", description="Successor id when superseded.")
    updated_turn: int = Field(default=0, ge=0, description="Turn that last touched this.")


class AgendaItem(BaseModel):
    """One planner agenda item, optionally serving hypotheses."""

    model_config = ConfigDict(frozen=True)

    item: str = Field(min_length=1, description="Planned follow-up.")
    for_hypotheses: tuple[str, ...] = Field(
        default=(), description="Hypothesis ids this serves; dangling ids refused."
    )


class WorkingHypothesisDraft(BaseModel):
    """One proposed hypothesis with a raw confidence expression. Normalized on write."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable id within the run.")
    statement: str = Field(min_length=1, description="Hypothesis text.")
    confidence: str = Field(min_length=1, description="Agent's literal expression.")
    citations: tuple[ClaimCitation, ...] = Field(default=(), description="Banked rows only.")
    status: HypothesisStatus = Field(default=HypothesisStatus.OPEN)
    superseded_by: str = Field(default="", description="Successor id when superseded.")
    updated_turn: int = Field(default=0, ge=0, description="Turn that last touched this.")


class MemoryWriteProposal(BaseModel):
    """Parsed agent memory proposal. Unknown keys stripped, never stored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    region: Literal["planner", "working"] = Field(description="Target region.")
    agenda: tuple[AgendaItem, ...] = Field(default=(), description="Planner agenda.")
    focus_terms: tuple[str, ...] = Field(default=(), description="Planner focus terms.")
    last_turn_summary: str = Field(default="", description="Planner turn summary.")
    hypotheses: tuple[WorkingHypothesisDraft, ...] = Field(
        default=(), description="Working set drafts, full-replace."
    )


class PlannerState(BaseModel):
    """Loop-owned planner snapshot. Serialized as the planner entry payload."""

    model_config = ConfigDict(frozen=True)

    agenda: tuple[AgendaItem, ...] = Field(default=(), description="Outstanding follow-ups.")
    focus_terms: tuple[str, ...] = Field(default=(), description="Narrowed query terms.")
    last_turn_summary: str = Field(default="", description="Previous turn in one line.")
    visited_refs: tuple[str, ...] = Field(default=(), description="Evidence refs already pulled.")
    provability: dict[str, int] = Field(
        default_factory=lambda: {"cited": 0, "partial": 0, "uncited": 0},
        description="Running cited/partial/uncited counts.",
    )
    v: int = Field(default=1, description="Payload schema version.")


class ClaimProposal(BaseModel):
    """Parsed agent claim draft. Citations checked against this turn's evidence."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    statement: str = Field(min_length=1, description="Claim text.")
    citations: tuple[ClaimCitation, ...] = Field(default=(), description="Cited rows.")
    orientation_only: bool = Field(
        default=False, description="True when built from non-citable context."
    )


class PullProposal(BaseModel):
    """Parsed agent evidence pull. Terms narrow the loop's next pull."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    query_terms: tuple[str, ...] = Field(
        default=(), description="Refining terms; empty refuses the pull."
    )


class ContextSection(BaseModel):
    """One context section. Order significant, provenance labeled."""

    model_config = ConfigDict(frozen=True)

    label: str = Field(min_length=1, description="Section label.")
    provenance: str = Field(min_length=1, description="Primary source; merged[0] when merged.")
    citable: bool = Field(description="False marks orientation-only context.")
    ref: str = Field(default="", description="Stable reference when citable.")
    excerpt: str = Field(default="", description="Bounded excerpt, never a secret.")
    merged: tuple[str, ...] = Field(
        default=(), description="Every contributing family:datasource:ref, in order."
    )


class CompiledContext(BaseModel):
    """Turn context. Bounded and ordered; absence is explicit, never a gap."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    frame_id: str = Field(min_length=1, description="Frame this context serves.")
    frame_version: str = Field(min_length=1, description="Frozen frame pin.")
    sections: tuple[ContextSection, ...] = Field(default=(), description="Best first.")
    absences: tuple[ContextSection, ...] = Field(
        default=(), description="Explicit absence per missed family, always complete."
    )
    truncated: bool = Field(default=False, description="True when ceilings cut.")


class ClaimCitation(BaseModel):
    """One cited row. Banked rows only; orientation context never cites."""

    model_config = ConfigDict(frozen=True)

    source: EvidenceSource = Field(description="Provider family that produced the row.")
    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    ref: str = Field(min_length=1, description="Stable row reference.")


class ClaimDraft(BaseModel):
    """One agent claim structured for proof. Uncited by default, never by accident."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    statement: str = Field(min_length=1, description="Claim text.")
    citations: tuple[ClaimCitation, ...] = Field(default=(), description="Banked rows only.")
    orientation_only: bool = Field(
        default=False, description="True when built from non-citable context."
    )
    provability: ProvabilityStatus = Field(
        default=ProvabilityStatus.UNCITED, description="Cited, partial, or uncited."
    )


class FaultCause(StrEnum):
    """Closed triage-cause vocabulary. The classifier ranks these, never invents."""

    SESSION = "session"
    CACHE = "cache"
    CONFIG = "config"
    DATA = "data"
    RULE = "rule"
    RUNTIME = "runtime"
    ENV = "env"
    UNKNOWN = "unknown"


class AlternateCause(BaseModel):
    """One ranked-down cause with its cited rows."""

    model_config = ConfigDict(frozen=True)

    cause: FaultCause = Field(description="Ranked-down cause.")
    fact_ids: tuple[str, ...] = Field(
        default=(), description="Citable compiled row refs supporting this cause."
    )


class ClassificationResult(BaseModel):
    """One deterministic triage classification. Pure value, no ports involved."""

    model_config = ConfigDict(frozen=True)

    primary: FaultCause = Field(description="First-match cause in strategy order.")
    primary_facts: tuple[str, ...] = Field(
        default=(), description="Citable compiled row refs supporting the primary."
    )
    alternates: tuple[AlternateCause, ...] = Field(
        default=(), description="Later matches in strategy order, causes deduplicated."
    )
    unknowns: tuple[str, ...] = Field(
        default=(), description="Explicit next probes, empty when evidence sufficed."
    )


class ReplayRecord(BaseModel):
    """Predicate-replay outcomes for one turn, derived from the evidence pull.

    Rows plus misses of the ROW family only. `partial` is true when a pull
    postdated the incident timestamp: rows are present but currency is
    unproven, so no confident DATA cause may ride them.
    """

    model_config = ConfigDict(frozen=True)

    rows: tuple[EvidenceRow, ...] = Field(default=(), description="ROW-family rows.")
    misses: tuple[MissedSource, ...] = Field(default=(), description="ROW-family misses.")
    partial: bool = Field(default=False, description="True when a pull was marked partial.")


class TurnRequest(BaseModel):
    """One agent turn. References in; the loop resolves shapes inside."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    frame_id: str = Field(min_length=1, description="Pre-reasoning frame, C08-owned.")
    frame_version: str = Field(min_length=1, description="Frozen frame pin.")
    kind: str = Field(default="", description="Investigation kind token; empty unknown.")
    references: tuple[RoutingReference, ...] = Field(
        default=(), description="Frame references as plain data for routing."
    )
    turn_index: int = Field(default=0, ge=0, description="Turn number in the run.")
    query: str = Field(default="", description="Turn focus text.")
    limit: int = Field(default=50, ge=1, description="Row ceiling for evidence pulls.")


class TurnResult(BaseModel):
    """One turn's outcome. The action tells the orchestrator what happened."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    turn_index: int = Field(ge=0, description="Turn number that produced this.")
    action: AgentAction = Field(description="Closed-vocabulary outcome.")
    done: bool = Field(default=False, description="True when the run should stop.")
    note: str = Field(default="", description="Machine-readable outcome note.")
    claim: ClaimDraft | None = Field(default=None, description="Draft on draft_claim.")
    scope_hints: tuple[ScopeHint, ...] = Field(
        default=(), description="Gateway datasource guidance the turn consumed."
    )
    repo_hints: tuple[RepoHint, ...] = Field(
        default=(), description="Repo ranking the loop resolved into scope."
    )
    routing_strategy: str = Field(
        default="", description="Engine of record: llm, deterministic, or empty when unrouted."
    )
    classification: ClassificationResult | None = Field(
        default=None,
        description="Deterministic triage classification for this turn, if computed.",
    )


class TurnRecord(BaseModel):
    """One recorded turn. Natural key plus derived turn key."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    turn_index: int = Field(ge=0, description="Turn number in the run.")
    frame_id: str = Field(min_length=1, description="Pre-reasoning frame, C08-owned.")
    frame_version: str = Field(min_length=1, description="Frozen frame pin.")
    action: AgentAction = Field(description="Closed-vocabulary outcome.")
    done: bool = Field(default=False, description="True when the run should stop.")
    note: str = Field(default="", description="Machine-readable outcome note.")
    error_kind: str = Field(default="", description="Typed halt kind, empty when none.")
    tokens_used: int = Field(default=0, ge=0, description="Tokens billed for the turn.")
    turn_key: str = Field(min_length=1, description="Derived replay key.")
    classification: ClassificationResult | None = Field(
        default=None,
        description="Recorded classification; replays return it without recompute.",
    )


class MemoryEntry(BaseModel):
    """One planner-state entry. Payload is JSON text by convention."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    key: str = Field(min_length=1, description="Entry key, unique per investigation.")
    payload: str = Field(default="{}", description="JSON-encoded planner state.")


class ClaimVerificationRequest(BaseModel):
    """One verification ask. Owned by the downstream proof path."""

    model_config = ConfigDict(frozen=True)

    claim: ClaimDraft = Field(description="Draft claim to ascertain.")


class ClaimVerificationResult(BaseModel):
    """One verification answer. Unverifiable until the proof path lands."""

    model_config = ConfigDict(frozen=True)

    verdict: VerificationVerdict = Field(description="Closed-vocabulary verdict.")
    reason: str = Field(default="", description="Why this verdict, in one line.")


@runtime_checkable
class ProviderPort(Protocol):
    """Call the model. Verbatim prompt in, typed completion out, failures typed."""

    async def complete(self, prompt: ProviderPrompt) -> ProviderCompletion:
        """Return the completion; raise typed failures, never model text errors."""
        ...


@runtime_checkable
class ContextCompilerPort(Protocol):
    """Compile turn context. Deterministic: same inputs, same sections."""

    async def compile(self, request: CompileRequest) -> CompiledContext:
        """Return bounded, ordered, provenance-labeled sections."""
        ...


@runtime_checkable
class MemoryPort(Protocol):
    """Persist planner state. DB-backed in production, fakes in tests only."""

    async def read(self, tenant_id: str, investigation_id: str) -> tuple[MemoryEntry, ...]:
        """Return stored entries for one investigation, oldest first."""
        ...

    async def write(self, entry: MemoryEntry) -> MemoryEntry:
        """Upsert one entry by (tenant, investigation, key). Returns it stored."""
        ...


@runtime_checkable
class ClaimVerificationPort(Protocol):
    """Ascertain claims. Stubbed until the C03 proof kernel lands."""

    async def verify(self, request: ClaimVerificationRequest) -> ClaimVerificationResult:
        """Return the verdict; unverifiable while the proof path is unwired."""
        ...


__all__ = [
    "AgentAction",
    "AgendaItem",
    "ClaimCitation",
    "ClaimDraft",
    "ClaimVerificationPort",
    "ClaimVerificationRequest",
    "ClaimVerificationResult",
    "CompiledContext",
    "CompileRequest",
    "ContextCompilerPort",
    "ContextSection",
    "ClaimProposal",
    "HypothesisConfidence",
    "HypothesisStatus",
    "MemoryEntry",
    "MemoryPort",
    "MemoryWriteProposal",
    "PlannerState",
    "PullProposal",
    "WorkingHypothesis",
    "WorkingHypothesisDraft",
    "ProvabilityStatus",
    "ProviderCompletion",
    "ProviderMessage",
    "ProviderPort",
    "ProviderPrompt",
    "TurnRecord",
    "TurnRequest",
    "TurnResult",
    "VerificationVerdict",
]
