# Design (DRAFT — for discussion): C01 agentic investigation orchestration

Status: draft. Open points are marked **[OPEN]** inline; decided points are marked **[DECIDED]** with the decision recorded. Nothing here is approved for build.

**Recorded changes (owner-confirmed):** (a) wiring lands now so workflow testing can start — builder, assembly, in-process runner, and a directly callable investigation API ship in phase 1; (b) HITL absence behavior — when no user information is attached for the tenant, the HITL node routes straight to the inconclusive end state instead of notifying into the void. This document redesigns the investigation run around an explicit split: the agent investigates (direction, judgment, tool use), deterministic logic gathers proof and scores confidence, and a human enters the loop when confidence lands in the middle band.

## Context

C02 owns a single-turn loop (`TurnLoopService.run_turn`) that sequences routing, evidence pull, compile, provider call, one action, and recording in-process, with no multi-turn driver and no durable engine. Memory returns to the agent through three coupled paths — `MemoryPort` planner/working regions, per-turn `CompileRequest` recompilation of everything, and silent `_remember_pulls` merges — which makes the context lifecycle hard to reason about and harder to bound. The investigation goal is to proceed and gather information across code, database, and logs; failing to conclude reliably is an acceptable outcome. Confidence below threshold must pull a human into the loop rather than forcing a guess. This design replaces the flat turn loop with a node graph: deterministic sweeps gather at high volume without burning tokens, the agent deliberates in a tight token budget with tool calls inside its loop, deterministic verification maps proof to a confidence number, and a gate routes to conclude, resume gathering, human guidance, or inconclusive close.

Conventions inherited unchanged: frozen Pydantic `*Request` in / `*Result` out (never shared), `runtime_checkable` ports, one `AsyncEngine` per process held by `EnginePool` with sessions checked out by repositories, transactional outbox with idempotency keys, decorators (`@traced`, `@timed`, `@tenant_scoped`, `@retry_typed`, `@quota_guarded`, `@redacted`, `@budgeted`) at every port and activity boundary, and the IAP confidence vocabulary (`LOW` below 0.4, `MEDIUM` 0.4–0.7, `HIGH` above 0.7; entity binding floors 1.0 exact / 0.8 normalized stay as-is inside sweeps).

## References

- [ADR-003 Temporal durable engine](docs/architecture/ADR-003-temporal-durable-engine.md) — Temporal remains the durable engine; checkpoint state is never durable execution history; replay determinism and idempotent retry are proven at the C01 boundary.
- [Component build map](docs/architecture/component-build-map.md) — C01 is Kind-E worker/orchestration, depends on C02, C03, C04, C07, C08, C09, C10, C11 through ports; workflows call application services only via ports.
- [Repo guiding agent design](docs/design/repo-guiding-agent.md) — R6 agentic loop with tool calls, TOOL-role history, and budget guards; the INVESTIGATE node reuses this loop pattern one level up.
- [Repo capability registry and probe](docs/design/repo-capability-registry.md) — self-describing extractors, repo-scan probe, coverage verdicts, procedural-fact admission, and investigation-time fact revalidation; the VERIFY step consumes its revalidation doctrine.
- [DES problem-frame context](docs/reference/DES-problem-frame-context-v1.0.md) — Binding thresholds section (1.0 exact, 0.8 normalized floors) informing the unchanged entity-binding behavior inside sweeps.

No `docs/dev/architecture.md` exists in the project; the architecture source of truth is `docs/architecture/` (ADRs plus component-build-map), which needs no changes for this draft.

## Goals / Non-Goals

**Goals:**

- Node-graph workflow (`open_run`, `authorize`, `SWEEP`, `INVESTIGATE` with inner tool loop, `VERIFY`, `GATE`, `HITL`, `conclude`, `sweep` janitor) with one activity per node edge and replay-safe idempotency keys throughout.
- Deterministic evidence sweeps across all five families at high volume with zero model calls, output as compactions (new refs, hit/miss counts, content digests).
- Agentic deliberation with in-loop read-only tool calls; tight token budget counts deliberation rounds only, never tool invocations.
- Deterministic verification (citation mapping, cross-family corroboration, refutation checks) producing a run confidence number in the IAP 0.4/0.7 bands.
- Human-in-the-loop as notify plus await-feedback activities with deadline, reminders, and resume/timeout paths; inconclusive close as a first-class terminal state with itemized gaps.
- Split budgets: token-burning work tight, non-token work high-limit; HITL cycles capped at 3 per run.

**Non-Goals:**

- Temporal worker deployment and namespace topology (worker process shape deferred to phase 2).
- C03 proof kernel and C09 knowledge capture — verification here is evidence mapping, not proof; C03 plugs in later without changing the gate.
- New edge routes, chat surfaces, or CLI for runs (C12 work, later).
- The content-logging exception mechanics (specified separately; default prohibition holds until that decision lands).

## Decisions

### D1: One workflow, named step nodes, no child workflows

**Decision:** The run is a single `RunInvestigationWorkflow` (`workflow_id = investigation_id`) whose body reads as the node graph: open, authorize, sweep, investigate (self-looping), verify, gate, hitl, conclude, plus the scheduled `sweep` janitor outside the run. Each step is a named node with entry log, activity invocation, and exit log. No child workflows.

```python
# src/inquest/orchestration/workflows.py
from temporalio import workflow

from inquest.orchestration import activities
from inquest.orchestration.model import (
    RunResult,
    RunStatus,
    StartRunRequest,
)


@workflow.defn
class RunInvestigationWorkflow:
    """One investigation run. Single history, single lifecycle, single narrative."""

    def __init__(self) -> None:
        self._cancel_requested = False
        self._request: StartRunRequest | None = None

    @workflow.run
    async def run(self, request: StartRunRequest) -> RunResult:
        """Drive step nodes to a terminal state. Returns the recorded outcome."""
        self._request = request
        tenant_id = request.tenant_id
        investigation_id = request.investigation_id
        await workflow.execute_activity(
            activities.open_run,
            request,
            task_queue="inquest-runs",
            idempotency_key=f"{investigation_id}:open",
        )
        await workflow.execute_activity(
            activities.authorize,
            request,
            task_queue="inquest-runs",
            idempotency_key=f"{investigation_id}:authorize",
        )
        outcome = await self._investigate_loop(tenant_id, investigation_id)
        return await workflow.execute_activity(
            activities.close_run,
            (tenant_id, investigation_id, outcome),
            task_queue="inquest-runs",
            idempotency_key=f"{investigation_id}:close",
        )

    async def _investigate_loop(self, tenant_id: str, run_id: str) -> str:
        """Sweep, deliberate, verify, learn until the gate routes out."""
        while True:
            if self._cancel_requested:
                return "cancelled"
            await workflow.execute_activity(
                activities.sweep,
                (tenant_id, run_id),
                task_queue="inquest-runs",
                idempotency_key=f"{run_id}:sweep",
            )
            await workflow.execute_activity(
                activities.deliberate,
                (tenant_id, run_id),
                task_queue="inquest-runs",
                idempotency_key=f"{run_id}:deliberate",
            )
            verdict = await workflow.execute_activity(
                activities.verify,
                (tenant_id, run_id),
                task_queue="inquest-runs",
                idempotency_key=f"{run_id}:verify",
            )
            await workflow.execute_activity(
                activities.learn,
                (tenant_id, run_id),
                task_queue="inquest-runs",
                idempotency_key=f"{run_id}:learn",
            )
            routed = await self._gate(tenant_id, run_id, verdict)
            if routed != "continue":
                return routed

    @workflow.signal
    async def cancel(self) -> None:
        """Cooperative cancel. Checked between nodes, never mid-activity."""
        self._cancel_requested = True

    @workflow.query
    async def status(self) -> RunStatus:
        """Run status for operators. Reads the run row, never blocks."""
        assert self._request is not None
        return await workflow.execute_activity(
            activities.read_status,
            (self._request.tenant_id, self._request.investigation_id),
            task_queue="inquest-runs",
            idempotency_key=f"{self._request.investigation_id}:status",
        )
```

**Alternative considered:** Child workflow per phase (open/authorize/sweep/investigate/conclude as separate executions). Rejected — no phase has an independent lifecycle, independent timeouts, or external reuse; children would multiply version lines, fan out cancel/query handling, and fragment the audit history across executions for zero behavioral gain. The first realistic child-workflow candidate is a future fan-out of parallel per-hint sub-investigations, explicitly out of scope.

---

### D2: Tool calls live inside INVESTIGATE, not as turns

**Decision:** Within a deliberation round the agent may invoke read-only tools (graph reads via the existing dispatcher, evidence lookups) any number of times; tool results feed back into the same round's context. A turn (`TurnRecord`) closes only on one of the four recordable actions (`pull_evidence`, `write_memory`, `draft_claim`, `abstain`). Tool-call history reuses the TOOL-role message convention with call ids, so provider validation holds across rounds.

```python
# src/inquest/orchestration/steps/investigate.py
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.orchestration.model import DeliberateRequest, DeliberateResult

logger = get_logger(__name__)


@traced("orchestration.investigate.round")
@timed("orchestration.investigate.round")
async def deliberate_round(request: DeliberateRequest) -> DeliberateResult:
    """One agent round: deliberate, tool-call freely, close on one action.

    Tool invocations are cheap (no model call each) and capped high; only
    deliberation rounds count against the token budget.
    """
    logger.debug(
        "investigate round requested tenant_id=%s investigation_id=%s turn_index=%d",
        request.tenant_id,
        request.investigation_id,
        request.turn_index,
    )
    ...
```

**Alternative considered:** Every tool call as its own activity/turn. Rejected — it would meter cheap deterministic reads against the token budget and explode history length (hundreds of activities per run) for no audit benefit; the recordable action is the meaningful unit.

---

### D3: Verification is deterministic logic producing a banded number

**Decision:** `VERIFY` runs three pure stages over stored rows — citation mapping (claim citations intersected against citable refs, existing rule), corroboration (claims cited across distinct families outrank same-family repeats; contradicting evidence flips the hypothesis to `refuted`), and scoring (per-claim score from provability tier times corroboration breadth; run confidence as coverage-weighted aggregate over agenda items). Bands follow IAP: below 0.4 LOW, 0.4–0.7 MEDIUM, above 0.7 HIGH. Gate: at or above 0.7 conclude; 0.4–0.7 human loop; below 0.4 more sweeps while budget remains, else inconclusive.

```python
# src/inquest/orchestration/confidence.py
def score_claim(provability: str, families: frozenset[str]) -> float:
    """Per-claim score. Tier weight times corroboration breadth, capped at 1."""
    tier = {"cited": 1.0, "partial": 0.5, "uncited": 0.0}[provability]
    breadth = min(len(families), 3) / 3.0
    return round(tier * (0.5 + 0.5 * breadth), 3)


def run_confidence(claims: list[dict[str, object]], agenda_total: int) -> float:
    """Coverage-weighted aggregate. No claims with agenda open scores 0."""
    if not claims or agenda_total <= 0:
        return 0.0
    addressed = len({claim["agenda_id"] for claim in claims if claim["agenda_id"]})
    coverage = addressed / agenda_total
    mean_score = sum(claim["score"] for claim in claims) / len(claims)
    return round(coverage * mean_score, 3)


def band(confidence: float) -> str:
    """IAP buckets. Boundaries inclusive upward, matching normalize_confidence."""
    if confidence < 0.4:
        return "low"
    if confidence <= 0.7:
        return "medium"
    return "high"
```

**Alternative considered:** Model-graded confidence (ask the provider how confident it is). Rejected — self-graded confidence is uncalibrated and unauditable; the gate must act on computed proof coverage, never on the agent's self-report (agent expressions still normalize into hypothesis records via the existing vocabulary, but they don't move the gate).

Admitted knowledge entering this step is revalidated first, per the repo-capability-registry doctrine: corroboration counts only confirmed facts, mismatches land in the miss list with both digests, and deletion is unrepresentable. The gate never sees a score built on unchecked facts.

---

### D4: HITL is notify plus await-feedback activities, resume by default

**Decision:** The middle band pauses the workflow in a `HITL` node running two activities: `notify_human_activity` sends one keyed message (problem definition, confidence with band, claims by tier, itemized gaps, what is needed) through a new `MessageSinkPort`; `await_feedback_activity` waits for the guidance record with a deadline, re-sending reminders on each timeout slice up to the configured max. Guidance merges (human agenda at top priority, focus terms, verdict override, or `abandon`) and the run re-enters at `SWEEP`. Timeout or abandon closes inconclusive with the attempts recorded. Max 3 HITL cycles per run. Two human modalities ride this node (D8): offline store-plus-pull with email, and online chat session — the node is identical, only the sink and the feedback source differ.

### D8: Offline message store plus pull API and email; online chat session

**Decision [DECIDED]:** Two functional requirements, one node. When the user is offline, `notify_human_activity` persists the message to a new `hitl_message` store and sends an email about the pending guidance; the user (or their client) pulls from the store through a new read API, and submitted guidance lands as a `HitlGuidance` record that restarts the loop at `SWEEP`. When the user is online, a chat session serves the same payload live: the user inspects run progress (status, confidence, claims by tier, gaps) and posts guidance into the same `HitlGuidance` shape through the session. Both paths converge on one record type and one resume edge — offline and online differ only in transport and timing, never in semantics.

```python
# src/inquest/orchestration/model.py
from pydantic import BaseModel, ConfigDict, Field


class HitlMessage(BaseModel):
    """Persisted human-loop message. Pulled by offline clients, read live by chat."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    cycle: int = Field(ge=1, description="1-based HITL cycle in this run.")
    attempt: int = Field(ge=1, description="1-based send attempt in this cycle.")
    problem: str = Field(description="Problem definition snapshot for the human.")
    confidence: float = Field(description="Run confidence at notify time.")
    band: str = Field(description="low, medium, or high.")
    claims: str = Field(default="", description="Claims by tier, redacted preview.")
    gaps: tuple[str, ...] = Field(default=(), description="Itemized gaps needing direction.")
    needed: str = Field(default="", description="What the human is asked to decide.")
    channel: str = Field(default="store", description="store, email, or chat.")
    acknowledged: bool = Field(default=False, description="True once guidance lands.")
```

**Alternative considered:** Signal-only wakeups with no persisted message. Rejected — an offline user has nothing to pull, no audit trail of what was asked exists, and reminders have no content to repeat; persistence is what makes offline and online the same node.

```python
# src/inquest/orchestration/steps/hitl.py
import asyncio


async def await_feedback(
    tenant_id: str, run_id: str, cycle: int, *, wait_s: float, reminders_max: int
) -> str:
    """Wait for guidance, re-notifying on each timeout slice. Returns a terminal word."""
    for attempt in range(reminders_max + 1):
        try:
            async with asyncio.timeout(wait_s):
                return await _poll_guidance(tenant_id, run_id, cycle)
        except TimeoutError:
            await notify_human(tenant_id, run_id, cycle, attempt + 1, reminder=True)
    return "timeout"
```

The reminder loop is explicit activity logic with one timer branch — identical under the in-process runner and the Temporal worker (where the activity heartbeat carries the deadline). No workflow-timer handlers, no drift between the two runtimes.

---

### D9: Problem-statement matching with duplicate response and override

**Decision [DECIDED]:** At intake, the incoming problem statement is compared against open runs' problem definitions — by statement comparison (agentic similarity or deterministic term overlap; the comparison method is an implementation choice inside a `match_problem_activity`, not a hash equality check). On a match, the system responds identifying the suspected duplicate with its run status and confidence so far; the user may accept (follow the existing run) or override and create anyway — release changed, fix claimed, recurrence suspected are all legitimate reasons. An override creates a fully independent run: new `investigation_id`, no shared state, no coupling to the original's outcome. The two runs may converge on the same evidence; that is corroboration, not duplication.

**Alternative considered:** Hash-of-message dedup. Rejected — hashes equate byte-identical messages and miss every real duplicate (reworded reports of the same failure), while false-positive matches on the hash would block legitimate re-investigations with no override path.

---

```python
# src/inquest/orchestration/model.py
from pydantic import BaseModel, ConfigDict, Field


class RunStatus(BaseModel):
    """Operator-facing run snapshot. Read-only, never blocks, no payloads."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Natural key.")
    status: str = Field(description="pending, running, done, cancelled, failed, inconclusive.")
    turn_index: int = Field(default=0, ge=0, description="Deliberation rounds executed.")
    confidence: float = Field(default=0.0, description="Latest verify score.")
    band: str = Field(default="low", description="low, medium, or high.")
    hitl_cycles: int = Field(default=0, ge=0, description="Human-loop cycles used.")
    tokens_used: int = Field(default=0, ge=0, description="Summed turn tokens.")


class HitlGuidance(BaseModel):
    """Human direction merged on resume. Recorded inputs, never silent edits."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Owning investigation.")
    agenda: tuple[str, ...] = Field(default=(), description="Human agenda items, top priority.")
    focus_terms: tuple[str, ...] = Field(default=(), description="Human focus terms.")
    verdict_override: str = Field(default="", description="forced conclude or empty.")
    abandon: bool = Field(default=False, description="True stops the run as inconclusive.")
    cycle: int = Field(ge=1, description="1-based HITL cycle in this run.")
```

**Alternative considered:** Temporal signal-wait for human input. Rejected for v1 — signals require a live connected client holding workflow handles; the activity pair works identically under the in-process runner (phase 1) and the Temporal worker (phase 2), and reminders/timeouts are explicit activity logic rather than timer-handler branches. Signal-based cancel stays (D1) since cancellation is fire-and-forget, not a conversation.

---

### D10: HITL absence routes to the end state

**Decision [DECIDED]:** When no user information is attached to the run (direct-API invocation with no session user — the only production-possible absence, since sessions always carry a user), the HITL node takes the absence path: no notify is sent, no wait starts, no cycles burn — the run routes directly to `close: inconclusive` with `note="no-user"`. For sessioned runs, contact resolves along the chain run user → tenant contact → application owner; if none resolves, the same shortcut applies with `note="no-human-channel"`. Absence is detected, not assumed: the node resolves contact first and logs the branch (`human_channel: none|store|chat`, `reason: no-user|no-human-channel`). An investigation that cannot reach a human must still reach an end state, never park in `running` waiting on nobody. Contact fields live on the user record, tenant contact, and application owner respectively — never on the tenant profile, which carries no user identity by design.

### D11: Per-node activities in the workflow; the loop driver is the in-process entry

**Decision [DECIDED, revised on review B1]:** The workflow invokes per-node activities (`sweep`, `deliberate`, `verify`, `learn`, `hitl`, `close`), each independently retryable under its own idempotency key. `run_investigation_loop` in `steps/loop.py` is the *same sequence* as a plain driver for direct operator use and testing — one implementation of the order, two entry points (direct call vs workflow step). It is not itself a Temporal activity wrapping the loop; that shape would replay the whole investigation per failure and defeat per-node retry. Resumability in both paths comes from idempotent per-turn and per-round keys, never from re-running completed nodes.

**Alternative considered:** One loop activity invoked by the workflow step. Rejected — a single activity boundary around the whole loop makes every failure (including a late HITL timeout) replay the entire investigation, and per-node retry policies (cheap re-sweep vs expensive re-deliberate) become inexpressible.

### D12: Learnings are facts scoped to repo-service-component, admitted at 0.9 or by human

**Decision [DECIDED]:** The loop gains a `LEARN` step after `VERIFY`. It proposes candidate facts derived from *sources* (evidence rows behind supported claims — e.g. "offer is qualified and provided by the offers service", "Shopping service updateShoppingCart runs cart rules which can change customer choices; offer issues need investigation into cart rules"), each scoped to its repo, service, and component with source refs attached. Admission is by confidence: fact confidence at or above 0.9 admits automatically (idempotent write, corroboration counted on re-proposal); below 0.9 routes to human review — inside the investigation by attaching pending facts to the HITL payload, or outside it through a proposed-facts review queue with approve/reject. Knowledge is facts derived from sources, so a source scan may propose facts with `source-scan` provenance independently of any run; the investigation path is one proposer, not the only one. Conclusions may be wrong while sources stand — admission records the fact, never the claim that surfaced it.

```python
# src/inquest/orchestration/model.py
from pydantic import BaseModel, ConfigDict, Field


class FactProposal(BaseModel):
    """Candidate fact from one investigation. Admitted at 0.9 or by human."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Proposing run.")
    subject: str = Field(min_length=1, description="What the fact is about.")
    predicate: str = Field(min_length=1, description="Relation, closed verb set.")
    object: str = Field(min_length=1, description="Value or target of the relation.")
    repo_root: str = Field(default="", description="Owning repo scope, may be empty.")
    service: str = Field(default="", description="Owning service scope, may be empty.")
    component: str = Field(default="", description="Owning component scope, may be empty.")
    source_refs: tuple[str, ...] = Field(
        default=(), description="Evidence refs grounding the fact, family:ref form."
    )
    confidence: float = Field(description="Fact confidence at proposal time.")
    provenance: str = Field(default="", description="investigation:<id> or source-scan:<digest>.")
```

```python
# src/inquest/knowledge/persistence/models.py (C09 owns the table; D12 shapes unchanged)
from sqlalchemy import JSON, Boolean, DateTime, Float, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid


class KnowledgeFactRow(InvestigationsBase):
    """Admitted or proposed fact. Natural key is tenant plus subject, predicate,
    object, and scope; re-proposal corroborates instead of duplicating."""

    __tablename__ = "knowledge_fact"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "subject",
            "predicate",
            "object",
            "repo_root",
            "service",
            "component",
            name="uq_fact_tenant_spo_scope",
        ),
        Index("ix_fact_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    predicate: Mapped[str] = mapped_column(String(64), nullable=False)
    object: Mapped[str] = mapped_column(Text, nullable=False)
    repo_root: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    service: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    component: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    source_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    corroborated_by: Mapped[int] = mapped_column(nullable=False, default=1)
    provenance: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="proposed")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["HitlMessageRow", "InvestigationRunRow", "KnowledgeFactRow"]
```

Status vocabulary: `proposed → admitted | rejected`. Auto-admit at fact confidence at or above 0.9 (config `fact_auto_admit`, default 0.9 — deliberately stricter than the 0.7 conclude band: acting on a conclusion is cheaper than enshrining it as knowledge). Re-proposal of an admitted fact increments `corroborated_by` and refreshes `confidence` upward, never duplicates. Rejected facts stay readable for audit but never surface.

**Alternative considered:** Admitting conclusions directly as knowledge. Rejected — conclusions embed investigation-specific reasoning that may not transfer; only source-grounded facts with refs survive the proposing run. A second alternative, human-approving every fact with no auto path, was rejected for volume: high-confidence extractions should not wait on humans.

### D13: Knowledge is a first-class C09 component and an investigation prerequisite

**Decision [DECIDED]:** Knowledge build and retrieval live in their own component (`src/inquest/knowledge/`, `components/c09-knowledge/`), not inside orchestration. C01 depends on C09 through ports exactly like it depends on C04/C11: the `orient` step consults knowledge before the first sweep, `deliberate` compiles admitted facts into context, and `verify` corroborates claims against them. The `knowledge_fact` table moves to C09 ownership (persistence under `src/inquest/knowledge/persistence/`, migration in the C09 chain position) — D12's shapes are unchanged, only their home moves. Rationale: facts outlive runs, serve non-investigation readers (review queue, future chat), and need independent versioning of build vs retrieval logic; burying them in the orchestrator would couple run lifecycle to knowledge lifecycle.

```python
# src/inquest/knowledge/model.py
from pydantic import BaseModel, ConfigDict, Field


class FactQuery(BaseModel):
    """One retrieval ask. Exact first, scoped subtree second, similar last."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    subject: str = Field(default="", description="Exact subject match, empty skips.")
    repo_root: str = Field(default="", description="Scope subtree root, empty skips.")
    service: str = Field(default="", description="Service scope filter, empty skips.")
    text: str = Field(default="", description="Similarity fallback input, empty skips.")
    limit: int = Field(default=20, ge=1, description="Max facts back.")


class FactRead(BaseModel):
    """One admitted fact as retrieved. Audit trail attached, never bare text."""

    model_config = ConfigDict(frozen=True)

    subject: str = Field(description="What the fact is about.")
    predicate: str = Field(description="Relation, closed verb set.")
    object: str = Field(description="Value or target of the relation.")
    repo_root: str = Field(default="", description="Owning repo scope.")
    service: str = Field(default="", description="Owning service scope.")
    component: str = Field(default="", description="Owning component scope.")
    source_refs: tuple[str, ...] = Field(default=(), description="Grounding refs.")
    confidence: float = Field(description="Admission-time confidence.")
    corroborated_by: int = Field(default=1, description="Independent confirmations.")
    provenance: str = Field(description="investigation:<id> or source-scan:<digest>.")
    match_kind: str = Field(default="exact", description="exact, scoped, or similar.")


class KnowledgeCapturePort:
    """Writes: propose, admit, reject. Async, runtime_checkable."""

    async def propose(self, proposal: FactProposal) -> str:
        """Record a candidate; returns proposed or admitted by the 0.9 rule."""
        ...

    async def review(self, tenant_id: str, fact_id: str, verdict: str) -> None:
        """Human approve/reject from inside or outside a run. Unknown ids fail."""
        ...


class KnowledgeRetrievalPort:
    """Reads: exact, scoped, similar. Async, runtime_checkable."""

    async def lookup(self, query: FactQuery) -> tuple[FactRead, ...]:
        """Ordered exact, then scoped subtree, then similar. Empty is valid."""
        ...
```

Build sources, in priority order: (1) investigation `LEARN` proposals (D12 — the first live proposer); (2) human-curated facts through the review API (operator asserts, same shapes, `provenance=curated`); (3) source-scan mining later (code patterns like the cart-rules example, `provenance=source-scan:<digest>` — explicitly phase 2, same admission rule, no new shapes). Retrieval order is exact match, then scope-subtree walk (repo, then service, then component — the hierarchy from your examples: an offer question surfaces offers-service facts first, then the linked "offer issues → cart rules" cross-scope fact), then similarity fallback (agentic or deterministic comparison, same doctrine as D9 problem matching — never a hash).

Prerequisite wiring into the loop: `orient` issues a `FactQuery` from frame refs plus query terms and merges hits into focus terms and scope hints (a linked fact like "offer issues → cart rules" widens the sweep to the cart scope before the first sweep runs); `deliberate` compiles admitted facts as a context section alongside evidence; `verify` counts matching admitted facts as corroboration breadth. Knowledge never blocks a run — empty lookup results route blind, exactly like empty scope hints.

**Alternative considered:** Knowledge tables owned by C01 with retrieval as internal helpers. Rejected — it fuses run lifecycle to knowledge lifecycle, denies non-run readers a port, and repeats the exact embedding mistake this redesign removes from C02's loop.

### D5: Inconclusive is terminal and itemized

**Decision:** `close_run_activity` writes one of `done | cancelled | failed | inconclusive`. Inconclusive carries the established record (supported claims with citations, refuted items) plus itemized gaps (agenda items without coverage, claims without corroboration, families with no hits). It is reported, alarmed on nothing, and retried never — a new run requires explicit resubmission.

**Alternative considered:** Treating low-confidence close as `failed`. Rejected — failure implies malfunction and pages someone; "cannot conclude reliably" is a legitimate investigation outcome and must be distinguishable in every downstream consumer (reports, metrics, review queues).

---

### D6: Split budgets — tokens tight, everything else high; calibration is testing

**Decision [DECIDED]:** `OrchestrationConfig` carries two budget families. Token-burning work is tight: 8–12 deliberation rounds per run, 60s per round, 100k token ceiling retained, 50-section compile cap. Non-token work is high-limit: sweep rounds in the hundreds with per-family call caps in the hundreds, unbounded verify passes over stored rows, tool calls inside rounds capped high but outside the token count. HITL cycles max 3 with 24h feedback waits; run wall-clock 7 days excluding waits. Only deliberation rounds, token sums, and HITL cycles gate termination; sweep/verify/tool volume never ends a run, only slows it.

**Alternative considered:** A single turn counter for everything (current behavior). Rejected — it prices a free deterministic sweep the same as a model call, which is exactly the distortion that keeps runs short and shallow; the platform goal is hundred-turn evidence hunts that are cheap everywhere except deliberation.

Band calibration is a testing concern, not a design-time one: whether the system performs at the 0.4/0.7 bands is measured post-development, pre-release, against the benchmark — the design ships the bands as configured, and calibration (if needed at all) happens then, never as a design loop now.

---

### D7: Memory discipline — agent writes direction, stages own merging

**Decision:** The provider may only append direction records (agenda items, focus terms, hypotheses with normalized confidence). All merging — ref dedup into `visited_refs` (cap 500, tail-kept), evidence compaction, planner snapshot writes — happens in deterministic activities (`compact_activity`, `record_progress_activity`), never silently inside the turn and never by the model. The compile step renders compactions plus deltas since the last round, not the raw accumulation, so context regrows sublinearly with run length.

**Alternative considered:** Keeping current behavior (provider writes memory directly, silent `_remember_pulls` merges). Rejected — it mixes judgment with bookkeeping, lets state mutate behind the agent, and recompiles everything every turn, which is the cost curve this redesign exists to break.

## Data Storage

```python
# src/inquest/orchestration/persistence/models.py
"""Run rows. C01 owns run lifecycle state only; turns and claims stay C02-owned."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class InvestigationRunRow(InvestigationsBase):
    """One investigation run. Natural key is tenant plus investigation id."""

    __tablename__ = "investigation_run"
    __table_args__ = (
        UniqueConstraint("tenant_id", "investigation_id", name="uq_run_tenant_investigation"),
        Index("ix_run_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    frame_id: Mapped[str] = mapped_column(String(128), nullable=False)
    frame_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v2")
    kind: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    turn_index: Mapped[int] = mapped_column(nullable=False, default=0)
    confidence: Mapped[float] = mapped_column(nullable=False, default=0.0)
    confidence_band: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    hitl_cycles: Mapped[int] = mapped_column(nullable=False, default=0)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["InvestigationRunRow"]
```

Status vocabulary is closed: `pending → running → done | cancelled | failed | inconclusive`, plus janitor `pending → failed`. No backward edges; resubmission creates nothing new (natural-key replay returns the recorded outcome), it only re-reads.

```python
class HitlMessageRow(InvestigationsBase):
    """Persisted human-loop message. Natural key adds cycle plus attempt."""

    __tablename__ = "hitl_message"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "investigation_id",
            "cycle",
            "attempt",
            name="uq_hitl_tenant_investigation_cycle_attempt",
        ),
        Index("ix_hitl_tenant_investigation", "tenant_id", "investigation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    cycle: Mapped[int] = mapped_column(nullable=False, default=1)
    attempt: Mapped[int] = mapped_column(nullable=False, default=1)
    problem: Mapped[str] = mapped_column(Text, nullable=False, default="")
    confidence: Mapped[float] = mapped_column(nullable=False, default=0.0)
    band: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    claims: Mapped[str] = mapped_column(Text, nullable=False, default="")
    gaps: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    needed: Mapped[str] = mapped_column(Text, nullable=False, default="")
    channel: Mapped[str] = mapped_column(String(16), nullable=False, default="store")
    acknowledged: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


__all__ = ["HitlMessageRow", "InvestigationRunRow"]
```

## Data Structures

Input and output shapes are separate, frozen, never shared. Core run shapes:

```python
# src/inquest/orchestration/model.py
from pydantic import BaseModel, ConfigDict, Field


class StartRunRequest(BaseModel):
    """Open a run. Replay-safe on the natural key."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Natural key, workflow id.")
    frame_id: str = Field(min_length=1, description="C08 frame id, opaque to C01.")
    frame_version: str = Field(default="v2", description="Frozen frame pin.")
    kind: str = Field(default="", description="Investigation kind token.")
    query: str = Field(default="", description="Turn focus text, never logged raw.")


class RunResult(BaseModel):
    """Terminal outcome. Inconclusive is a result, never an error."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    investigation_id: str = Field(min_length=1, description="Natural key.")
    status: str = Field(description="done, cancelled, failed, or inconclusive.")
    turns: int = Field(default=0, ge=0, description="Deliberation rounds executed.")
    sweeps: int = Field(default=0, ge=0, description="Sweep rounds executed.")
    tool_calls: int = Field(default=0, ge=0, description="In-loop tool invocations.")
    hitl_cycles: int = Field(default=0, ge=0, description="Human-loop cycles used.")
    cited: int = Field(default=0, ge=0, description="Claims proven.")
    partial: int = Field(default=0, ge=0, description="Claims partly proven.")
    uncited: int = Field(default=0, ge=0, description="Claims unproven.")
    tokens_used: int = Field(default=0, ge=0, description="Summed turn tokens.")
    note: str = Field(default="", description="Machine-readable terminal note.")
```

Plus per-step `*Request`/`*Result` pairs (`OpenRunRequest`, `SweepResult` with hit/miss counts and digest, `VerifyResult` with confidence and band, `HitlResult` with guidance or timeout) and the `HitlGuidance` shape in D4. `MessageSinkPort` (new seam, `send` only) carries HITL notifications; the inbound leg is the guidance record read, not a second port.

## Interfaces

No new CLI surfaces in this phase. The user-facing surfaces are:

- **HITL notification payload** (via `MessageSinkPort`): problem definition (tenant excluded from body — the sink addresses by tenant), confidence with band, claims by tier with citations, pending facts awaiting approval with their source refs, itemized gaps, what is needed (coverage target, corroboration target, verdict, or fact decisions), reply channel reference, and cycle/attempt counters. Human-visible by definition; claim statements pass the same redaction pass as debug previews.
- **Fact review surface** (outside any run): list `proposed` facts for a tenant plus approve/reject per fact id — same verdict semantics as in-run HITL fact approval, usable any time. Rejected facts stay readable for audit, never surface.
- **Offline pull API** (new edge read route, tenant-scoped): list unacknowledged `HitlMessage` rows for an investigation (`GET` with `tenant_id` + `investigation_id`, newest first), plus guidance submit (writes `HitlGuidance`, flips `acknowledged`, resumes the workflow). Reads validate and delegate; they never touch run state directly.
- **Online chat session**: serves the same payload live — progress inspection (status, confidence, claims by tier, gaps from the run row plus latest verify output) and guidance posting into the identical `HitlGuidance` shape. Offline and online converge on one record type.
- **Duplicate response** (intake-time): on problem-statement match, the system answers with the suspected duplicate's run status and confidence so far, plus the override path; override creates the independent run with no coupling.
- **Status query** (workflow query in phase 2; run-row read in phase 1): `status`, `turn_index`, `confidence` + band, claims by tier, tokens used, `hitl_cycles`. Read-only, never blocks.
- **MCP**: unchanged — the repo-graph tools already exposed stay as-is; run control is not exposed over MCP in this phase.

## Implementation Detail

Module layout (one file per step, activities beside their step):

```text
src/inquest/orchestration/
  __init__.py  model.py  config.py  confidence.py  services.py
  runs.py            # DbRunStore (pending to terminal transitions)
  steps/
    __init__.py  open.py  authorize.py  sweep.py  investigate.py
    verify.py    learn.py hitl.py  close.py
  loop.py            # run_investigation_loop: the shared sweep/deliberate/verify/gate/learn
                     # driver — called directly by operators/tests AND by the
                     # workflow investigate step (D11). Resumable per turn key.
  workflows.py       # phase 2: RunInvestigationWorkflow (D1)
  runner.py          # InProcessInvestigationRunner / TemporalInvestigationRunner
components/c01-orchestration/
  manifest.py  interface.py  config.py  README.md  tests/
```

C09 first-class component (prerequisite to the loop, D13) — own package, own chain:

```text
src/inquest/knowledge/
  __init__.py  model.py  config.py  services.py
  capture.py             # propose/admit/reject (KnowledgeCapturePort)
  retrieval.py           # exact/scoped/similar lookup (KnowledgeRetrievalPort)
  curate.py              # human-curated intake now; source-scan mining later
  persistence/           # models.py (knowledge_fact), repositories.py, stores.py
components/c09-knowledge/
  manifest.py  interface.py  config.py  README.md  tests/
```

`OrchestrationConfig` (env prefix `INQUEST_ORCHESTRATION_*`, frozen, extras forbidden): `max_turns` (default 12 deliberation rounds — the token budget counts provider invocations only, never sweeps, tool calls, or verify passes), `turn_timeout_s` (60.0), `sweep_rounds_max` (default 200), `token_ceiling` (100000, retained), `fact_auto_admit` (default 0.9 — deliberately stricter than conclude), `hitl_cycles_max` (3), `hitl_wait_s` (86400.0), `hitl_reminders_max` (3), `pending_timeout_s` (300.0), `temporal_endpoint` (empty selects the in-process runner), `temporal_namespace`, `temporal_task_queue`. No secrets; no behavior switches beyond the runner selection. Hundred-turn evidence hunts are sweeps and tool calls, which are high-limit by design — the 12-round cap bounds judgment calls, not gathering.

Step-to-activity binding:

| Step node | Activities | Idempotency key | Terminal exit |
|---|---|---|---|
| `open_run` | `start_run_activity` | `investigation_id` | `pending` row, or replay-hit `RunResult` |
| `authorize` | `submit_dispatch_activity` | `dispatch_key` | granted onward; refused `failed`, run never starts |
| `orient` | `resolve_scope` plus `knowledge.lookup` | `investigation_id:orient` | scope hints widened by linked facts (e.g. offer question pulls cart scope); empty lookup routes blind |
| `SWEEP` | `fanout_sweep_activity` then `compact_activity` | sweep round digest | compaction (refs, hits/misses, digest) |
| `INVESTIGATE` | `run_investigation_loop` (deliberate rounds, in-loop tool calls; admitted facts compiled as a context section) | per-turn `turn_key`; resumes from last recorded turn | `TurnResult` per round; ends on `done`, budget, fault, cancel |
| `VERIFY` | `map_citations` then `corroborate` (admitted facts count as corroboration breadth) then `score` | verify round digest (pure recompute) | confidence plus band |
| `LEARN` | `propose_facts` then `admit_or_queue` | fact natural key (re-proposal corroborates) | `+N admitted` / `+M proposed`; the outside review queue is the default sink for sub-0.9 facts (it always exists), HITL attachment is the fast path when a cycle is active |
| `HITL` | `check_contact`, then `notify_human` plus `await_feedback` (or absence shortcut) | `run:hitl:cycle:attempt` | guidance (merge, back to `SWEEP`) or timeout/abandon (inconclusive) |
| `conclude` | `close_run_activity` | `investigation_id:close` | `RunResult` plus run row plus outbox |

`build_orchestration_services(pool, turns, claims, runs, evidence, profiles, router, config, ledger)` returns `(InvestigationRunnerPort,)`; Temporal bindings construct from the same ports. Every activity carries `@traced` + `@timed` on one shared op string, DEBUG entry plus terminal INFO landmark per the delta contract (counts, keys, digests on INFO; compact redacted previews on DEBUG only, behind flag, default off — see the decided logging rule). Log messages carry no `context_id`, `trace_id`, or equivalent: `investigation_id` is the sole join key, generated at creation time and present on every line. OTel spans still propagate internally for tracing; they are never rendered into message text. Investigation ids reuse the intake shape `i-` plus 12 hex from a CSPRNG (`secrets.token_hex(6)`), minted once in a shared `new_investigation_id()` — tenant scoping lives in the `tenant_id` column plus RLS, never in the id, so no tenant-seeded hashing (not unique-safe, couples identity to tenancy).

Phase order: phase 1 ports plus in-process runner plus run rows (no SDK); phase 2 Temporal definitions plus test-server integration; phase 3 `submit_dispatch` replacement and edge wiring.

## Migrations

Migrations, in dependency order: `investigation_run` (natural-key unique, tenant/status index, RLS policy), then `hitl_message` (tenant/investigation/cycle/attempt unique, tenant/investigation index, same policy), then `knowledge_fact` (tenant/SPO/scope unique, tenant/status index, same policy) — the fact table ships in the C09 chain position even though the investigation path proposes first; C09 tables never wait on C01 rows. No cross-database joins; turn/claim tables untouched. Downgrades drop policy then table, newest first. Offline SQL round-trip covered by the existing migration-chain test.

## Testing Philosophy

### Confidence scoring

Golden-test the pure functions in `confidence.py`: tier weights, corroboration breadth cap, coverage weighting, the empty and zero-agenda edges, and both band boundaries (0.4 and 0.7, inclusive upward) to match `normalize_confidence`. No I/O, no ports, byte-deterministic.

### Step isolation

Each `steps/*.py` activity is tested against scripted ports: open replays on duplicate keys without side effects; authorize fails the run on grant refusal without touching turns; sweep compactions are order-stable and digest-pinned; verify refuses unparseable citations rather than defaulting; HITL merges guidance at top priority and abandons cleanly; close writes row plus outbox atomically by key.

### Gate routing

Drive the gate over fixed verify outputs: at or above 0.7 concludes, 0.4–0.7 pauses to HITL, below 0.4 loops while sweep budget remains and closes inconclusive when spent. Cancel mid-gate routes to cancelled with the in-flight activity completed.

### HITL cycles

Scripted sink plus scripted guidance records: notify send keyed once per cycle, reminders capped, timeout closes inconclusive with attempts recorded, third-cycle timeout ends the run, `abandon` skips remaining cycles. Offline and online paths share the record shape: store-then-pull round-trips the persisted message, chat posts the identical guidance, both resume the same edge.

### Problem-statement matching

Similar but non-identical statements match (agentic or deterministic comparison — the method is asserted through behavior, not pinned); byte-identical hashes must not be the mechanism. Duplicate responses name the existing run with its status; override creates an independent run with no shared state, and the two runs' evidence overlap reads as corroboration. Regression cases pin both the match and the override paths.

### Fact admission

Propose-then-admit is golden-tested without I/O: cited claims with source refs become proposals; at or above 0.9 they admit, below they queue; re-proposal of an admitted fact increments corroboration instead of duplicating; rejected facts never surface. HITL fact approval inside a run and review-queue approval outside it share one verdict path, tested once. Source-scan provenance (no investigation attached) proposes through the same shapes.

### Knowledge retrieval ordering

Exact subject match first, scope-subtree walk second (repo, then service, then component — the offer/cart examples assert this order), similarity fallback last with the match kind recorded on every returned fact. Empty results are valid and route blind. Retrieval tests pin the ordering and the empty case; never-hash and never-block are asserted, not documented.

### Band performance

Calibration is post-development, pre-release testing: run the benchmark, report the conclude/HITL/inconclusive split at 0.4/0.7, and only then decide whether the bands move. No design changes flow from calibration without a new decision entry.

### Durability (phase 2)

Temporal test-server run of intake-to-close with scripted ports: kill-and-resume returns recorded outcomes per key, cancel signal stops between activities, status query never blocks, history replay is byte-deterministic.

## Documentation Plan

### `docs/design/orchestration-agentic-investigation.md` (this file, de-drafted on approval)

**Audience:** Implementers and reviewers.

Promote from draft to approved design on sign-off: resolve the inline OPEN points, record the content-logging exception decision, and freeze the band thresholds. The implementer builds phases 1–3 from this file alone.

### `tests/integration/README.md`

**Audience:** Developers.

Add the C01 run manifest on phase 2: what the test-server proves (intake-to-close, kill-and-resume, cancel, status), what stays stubbed (message sink scripted; no live human channel), and what remains deferred (C03/C09 wiring).

### `docs/plans/recommendations.md`

**Audience:** Session continuity.

Append OPEN items for the deferred surfaces on approval: live human channel behind `MessageSinkPort`, C03 proof kernel replacing evidence-mapping verification, C09 capture of concluded runs.

## Risks / Trade-offs

### Sweep volume without direction

**Risk:** Fixed fan-out across all families every round can store hundreds of rows per run, most irrelevant, with the agent filtering after the fact — storage and compile costs grow while relevance stays flat.

**Mitigation:** Compactions carry digests and hit/miss counts, so relevance is measurable per family per round; focus terms from the agent narrow subsequent rounds without breaking the fixed-fan-out rule (narrowing is a filter on the fixed set, never a skip). If volumes still dominate, per-family round caps tighten by config — a ceiling change, not a logic change.

### Confidence gaming by volume

**Risk:** Coverage-weighted aggregation rewards raising many low-quality claims; an agent could inflate run confidence with cited-but-trivial claims.

**Mitigation:** Agenda-gating — only claims linked to agenda items count toward coverage, and agenda items are validated on write (dangling refs refused, existing rule). Corroboration breadth further discounts single-family claims. Calibrate on benchmark before tightening.

### HITL latency dominates wall-clock

**Risk:** Three 24h waits make worst-case runs last days; operators may experience the platform as stalled.

**Mitigation:** Status query exposes `hitl_cycles`, wait deadline, and reminder count at all times; notifications carry the exact decision needed so humans answer fast; 7-day wall-clock excludes nothing but is alarmed at 80 percent. The alternative — deciding without the human — is the guess this design exists to prevent.

### Knowledge becomes stale or circular

**Risk:** Runs read admitted facts, propose refinements of them, and corroboration counts inflate from the same lineage restating itself — confidence compounds without new evidence.

**Mitigation:** Corroboration counts only independent provenances (distinct investigation ids or distinct source-scan digests); a re-proposal from the same run is a no-op. Facts carry admission-time confidence frozen; re-scoring uses stored evidence refs, never the proposing run's enthusiasm. Staleness review (facts unreferenced across N runs flagged for human re-check) is deferred to the C09 janitor, explicitly out of this phase.

### Wrong facts admitted automatically

**Risk:** A 0.9-confidence extraction grounded in misread evidence becomes queryable knowledge and misleads future investigations, compounding the original error.

**Mitigation:** Admission records source refs and provenance on every fact, so any fact traces to its evidence; corroboration counting means single-source facts stay distinguishable from multiply-confirmed ones; the band is config (`fact_auto_admit`) so a strict estate can raise it to 1.0 (human-only) without code changes. Rejected and admitted facts are both auditable.

### Single-history size at hundred-turn scale

**Risk:** Long runs with hundreds of sweep/deliberation activities bloat one Temporal history, slowing replay.

**Mitigation:** `continue-as-new` at the configured history limit carries only the run keys and counters forward; evidence and claims live in stores, never in workflow variables. The 500-turn threshold is config, tuned by observed history sizes.

## Open points for discussion

1. **[DECIDED — signed] Content logging on evidence degradation** — compact redacted previews (collapse, redact, truncate to 200 chars) on DEBUG lines only, behind a default-off flag with prod refusal, firing when evidence degrades (truncation, misses, dropped citations). Standing prohibition holds everywhere else; contract test names the exempted lines. Log join key is `investigation_id` only — no context/trace ids in message text.
2. **[OPEN] MessageSinkPort channel** — the first sink implementation is email (pending-guidance notice); chat session transport unwired; phase 1 scripts both behind the port. Channel choice determines payload shape limits.
3. **[DECIDED] Band calibration is testing, not design** — 0.4/0.7 ship as configured; whether the system performs at them is measured post-development, pre-release. No design loop on calibration.
4. **[DECIDED] Wiring lands in phase 1 for testing** — builder, assembly, in-process runner, and the directly callable `run_investigation_loop` ship first so operators test without a workflow; Temporal bindings follow. `submit_dispatch` replacement stays phase 3 for the reasons recorded.
5. **[DECIDED] HITL absence ends the run** — no resolvable human contact routes straight to `close: inconclusive` (`no-human-channel`); contact source is the tenant profile, exact field pinned in build.
