# Design: RepoGuidingAgent plus gateway scope hints

First step of the source-code onboarding run. The planner's first decision — which service to start from — moves into a standalone, independently testable routing agent. Its ranked output flows into the C04 gateway as ordering-only scope hints: performance, never admissibility. Deterministic v1, no model judgment, measurable top-k. LLM rerank is a port-compatible follow-up, taken only if measurement demands it.

## Context

The estate under analysis holds ~47 Java microservices (~8.4k files, ~1.9M LOC) with overlapping responsibilities: several services touch pricing, several touch checkout-adjacent flows. A planner that fans out blindly across all of them spends its turn budget before reasoning starts; a planner that guesses the starting service from model priors makes an unmeasurable judgment call at the most leveraged point in the run.

C08 frames the problem deterministically (kind, fingerprint, references) but says nothing about *where* to look. C02's planner owns scope but currently has no scoped starting point — its first move is unconstrained. C04's `EvidenceRequest` carries a hard `datasource_ids` scope (admissibility + grant discipline) but no notion of preference order, so every pull is either fully scoped by the caller or fully fanned out.

The router closes exactly this gap: frame in, ranked starting services out, hints into the gateway. This run assumes no database access, so routing signals are static inventory plus frame text only — no live catalogs, no log volumes, no grant-gated reads.

## References

- `docs/plans` run notes — source-code-only scope, measure-first mandate, hint semantics (performance only, hinted == unhinted results), Phase 0 boilerplate first.
- `src/inquest/intake/framing.py` — deterministic frame values (`frame_id`, kind, references) the router consumes; content-derived, tenant-scoped.
- `src/inquest/intake/model.py` — `ProblemFrame`, `FrameReference`, closed kind vocabulary.
- `src/inquest/evidence/model.py` — `EvidenceRequest` (`datasource_ids` hard scope), `EvidenceResult` (ranked rows, truncation flags, miss discipline), `EvidenceGatewayPort.retrieve`.
- `src/inquest/foundation/llm/` — `LlmCompletionPort` plus factory-built drivers. Unused by the deterministic v1; consumed by the planner and reserved for the rerank follow-up through the same port shape.
- `src/inquest/reasoning/model.py` — `ProviderPort` (existing C02 provider stub) and turn/planner values the step-zero wiring builds against.
- `docs/design/c08-intake-and-triage.md` — D1 one-problem-per-call; frames carry question identity, never service identity.

## Goals / Non-Goals

**Goals:**

- Standalone RepoGuidingAgent: frame in, ranked starting services out, testable alone with top-k goldens.
- Deterministic v1 ranking over closed signals (frame refs × repo inventory). No model calls on the routing path.
- Gateway `scope_hints`: ordered preference consumed for fan-out order and budget allocation; results identical with or without hints.
- Planner consumes the agent as step zero; the call and its outcome are logged and measured.
- Hint-hit rate ("fraction of evidence hits inside the hinted set") reported as a first-class benchmark metric.

**Non-Goals:**

- LLM-judged ranking in v1 — reserved as a port-compatible implementation behind the same contract, taken only on measured top-k misses.
- Static repo inventory — v1 reads an operator-provided snapshot (content-hash versioned); a table arrives only if the snapshot needs history.
- Multi-service fan-out planning, ownership inference, dependency-graph routing — the agent ranks starting points; traversal stays with C05/C07.
- Database-backed signals (catalog volumes, log shapes, grant maps) — excluded by the source-only run scope; the signal set grows when Oracle/logs land.
- Chat, CLI, or edge surfaces for routing questions.

**Requirements:**

- REQ-route-001: Given a framed problem and a repo inventory, the agent returns ranked candidates with reasons; the correct starting service for golden questions lands in the top-k.
- REQ-route-002: Gateway pulls with hints consult the same sources as pulls without hints. Untruncated pulls return byte-equal results; truncating pulls may differ only in which rows survive the cap, with hinted services preferred. Hints never add or remove a source.

## Decisions

### R1: Standalone agent behind its own port; planner calls it as step zero

The agent never holds the inventory — it reads it per call through a second port, so onboarding can add and remove repos through the same seam the router reads:

```python
# routing model (src/inquest/routing/model.py; plain strings, no intake import — see R7)
class RepoEntry(BaseModel):  # one inventory row, frozen
    repo_root: str  # checkout anchor (service dir or monorepo path)
    service_names: tuple[str, ...]  # services hosted here; usually one
    datasource_ids: tuple[str, ...]  # gateway scope keys for those services
    owns: tuple[str, ...] = ()  # owned nouns: tables, queues, API prefixes


class ScopeHint(BaseModel):  # one ranked candidate, frozen
    datasource_id: str
    rank: int  # 1-based position in this answer
    reason: str  # which signal fired, in one line


class RoutingRequest(BaseModel):  # frozen
    tenant_id: str
    frame_id: str  # the C08 frame being routed, by value only
    kind: str = ""  # investigation kind token; empty unknown
    references: tuple[RoutingReference, ...] = ()  # frame refs as plain data
    query: str = ""  # turn focus text; feeds name overlap only


class RoutingResult(BaseModel):  # frozen, ordered
    tenant_id: str
    hints: tuple[ScopeHint, ...]  # rank order; may be empty (no signal)


@runtime_checkable
class RepoGuidingAgentPort(Protocol):
    """Rank starting services. Deterministic: same frame plus inventory, same ranking."""

    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Return ranked candidates with reasons. Empty hints means route blind."""
        ...


@runtime_checkable
class RepoInventoryPort(Protocol):
    """Serve the repo inventory. Reads power routing; writes power onboarding."""

    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in stored order. Empty store routes blind."""
        ...

    async def add_or_update(self, entry: RepoEntry) -> None:
        """Upsert one entry keyed by repo_root. Onboarding writes through here."""
        ...

    async def remove(self, repo_root: str) -> None:
        """Delete one entry by repo_root. Unknown roots fail closed."""
        ...
```

The planner's first action is `route`, and the hints flow into the step-zero evidence pull. No heuristic lives in the planner: a standalone agent is testable without a loop, a gateway, or a model; a planner-embedded first guess would be none of those. Rejected: planner-owned heuristic routing (burns turn budget on routing mistakes, unmeasurable in isolation) and a pre-reasoning C08 step (C08 frames questions deterministically and stays judgment-free; ranking is judgment, even when deterministic).

### R2: Deterministic v1 over closed signals

Score = sum of fired signals, ties broken by `repo_root` sort (stable, auditable). Closed signal set for v1:

1. **Reference hit** — a frame reference value (table name, `table:pk` head, investigation UUID excluded) matches an entry's owned nouns. Highest weight.
2. **Name overlap** — normalized problem tokens intersect the entry's service-name tokens (`checkout` in problem × `checkout-service`). Bounded token lists, no stemming beyond casefolding.
3. **Kind prior** — `lookup` kinds up-rank entries owning the referenced investigation's origin service when the frame carries one; otherwise no-op. Documented, small weight.

Every hint carries the firing signal names in `reason` (`"ref:orders @ shop-checkout"`). No scores leave the agent — ranks and reasons only, so callers cannot over-fit to thresholds that v2 may reweight. Empty hints is a valid answer (no signal fired) and means exactly today's behavior downstream.

### R3: Hints are database-hint-like — performance only

`EvidenceRequest` gains one field; nothing else changes shape:

```python
scope_hints: tuple[ScopeHint, ...] = Field(
    default=(), description="Preference order for fan-out. Never admissibility."
)
```

Gateway behavior with hints present: consult hinted services first within the existing family order (hints reorder *services*, never families); expand to remaining granted scope on miss while budget lasts; skip hinted-but-ungranted services with the existing `ungranted:<reason>` miss. The `datasource_ids` hard scope keeps its exact semantics — hints and hard scope compose (hints order within scope). `ScopeHint.datasource_id` reuses the `EvidenceRow.datasource_id` vocabulary ("owning datasource or repo scope"), so no new identity scheme is introduced.

### R4: Hints reorder; they never narrow, and the gateway already consults everything

The gateway fans out to all configured sources every pull — hints only change consult order within multi-source families (catalog today; row stays single-source by design, code/table/log are single-scope until the estate-scale slice). No expansion machinery is needed because nothing is ever skipped: the consulted set with hints equals the set without. Truncation survival is the lever: hint-ordered rows survive caps preferentially, which is exactly the performance effect. A wrong hint therefore costs consult order, never coverage — the answer is still found, at worst in the same position as an unhinted pull. The alternative (escalate to the planner for re-route) was rejected for the same reason it always was: no round trip is needed when nothing was skipped.

### R5: Static inventory input, content-hash versioned, no migration

v1 takes the repo inventory as a frozen input value (operator-provided snapshot of `RepoEntry` rows). The snapshot's content hash is logged at build/first-use and asserted in goldens, so a stale inventory is measured drift, not silent rot. No table, no migration, no RLS surface: inventory is configuration shaped like data, and it stays that way until something needs its history — at which point that need gets its own design note.

### R6: LLM rerank is a second implementation, not a second port

If the benchmark reports top-k misses above the bar the run sets, a reranking implementation of `RepoGuidingAgentPort` (deterministic shortlist in, model-judged reorder out, reasons preserved plus model rationale) slots in behind the same contract, same goldens, same planner call. The Phase 0 `LlmCompletionPort` is its call path. No v1 code anticipates it beyond the port shape — which is the point of the port.

### R7: Planner wiring is a call, not a claim

Step zero calls `route`, records the returned hints on the turn, and passes them into evidence pulls as `scope_hints`. The planner never edits, reweights, or second-guesses hints — if hints are bad, the benchmark's hint-hit rate says so and R6 triggers. Planner judgment starts at step one, over evidence, not over routing.

## Data Storage

No migration. No new tables. The inventory snapshot is operator material (like the estate checkouts): versioned by content hash, referenced by value, never committed. The agent never holds it — it reads per call through `RepoInventoryPort`, today backed by a file store (`StaticRepoInventory` over the corpus file, read-modify-write under the blocking bridge); onboarding later adds and removes repos through the same port, which is why the write path exists now. Turn rows carry no hints in v1 — hints flow in-memory from the route call into the step-zero pull, and surface in the routing landmark log plus the benchmark's in-memory correlation. Persisting turn hints for audit is a follow-up, justified once measurement shows the routing worth auditing. The benchmark's hint-hit attribution derives from the retrieval ledger's per-service accounting, which Phase 3 establishes.

## Data Structures

Input and output schemas stay separate, never shared. `RoutingRequest` references the C08 frame by value (`frame_id`, kind, references) — never by row, never by live read. `RepoEntry` is inventory, not state: frozen, operator-supplied, hash-versioned, carrying the repo→gateway map (`datasource_ids`) so fan-out needs no glue lookup. `ScopeHint` is defined once and shared by value between the agent answer and the gateway request field (same frozen shape, no translation layer to drift). `RoutingResult.hints` may be empty; empty is today's behavior downstream, not an error.

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `RepoGuidingAgentPort` | `route(request) -> RoutingResult` | New; deterministic v1, scripted fake for planner tests |
| `RepoInventoryPort` | `list/add/remove` | New; file-backed v1, onboarding writes through the same seam later |
| `EvidenceGatewayPort` | `retrieve(request) -> EvidenceResult` | Unchanged shape plus optional `scope_hints`; `datasource_ids` semantics untouched |
| `LlmCompletionPort` | `complete(request) -> CompletionResult` | Phase 0 as-is; consumed by planner and reserved for rerank |

Builders land with services: `build_repo_guiding_agent(inventory)` returns the deterministic ranker; planner wiring is a call-site change (optional router on the loop and builder, hints into the step-zero pull), no new builder. No routes, no CLI, no new outbound clients.

## Implementation Detail

Assembly order: routing values (`RepoEntry`, `ScopeHint`, `RoutingRequest`, `RoutingResult`, agent port plus inventory port) → deterministic ranker plus unit tests → file-backed inventory store with add/remove round-trip → scripted fakes plus both port contracts → planner step-zero call passing hints to the step-zero pull → gateway `scope_hints` field with hint-ordered catalog fan-out → goldens (top-k, hinted==unhinted, hinted-service survival under truncation) → benchmark hookup (hint-hit rate).

```mermaid
graph TD
    F[C08 frame: kind + refs] --> R[RepoGuidingAgent.route]
    I[Static inventory snapshot] --> R
    R --> H[Ranked ScopeHints + reasons]
    H --> P[Planner step zero: record hints]
    P --> G[C04 retrieve with scope_hints]
    G -->|hit in hints| E[Evidence, hint-hit logged]
    G --> E[Evidence, hint-hit logged]
    G --> B[Ledger: per-service accounting]
    B --> M[Benchmark: hint-hit rate]
```

`route` carries `@traced("routing.route")` plus `@timed("routing.route")`, one `logger.debug` at entry (tenant, frame, inventory hash, reference count) and one `logger.info` landmark at exit (tenant, frame, hint count, top hint, firing signals). Gateway fan-out logs hint-ordered consult order at DEBUG and carries the existing INFO landmark unchanged, plus per-service ledger rows that make hint-hit attribution a query, not a log scrape. Every `except` carries the traceback per the house rule. No payloads, no problem text, no inventory contents in messages — counts, ids, and hashes only. `tests/foundation/test_port_logging.py` gains the routing boundary: one DEBUG plus one terminal INFO asserted.

## Migrations

None. No tables, no columns, no RLS predicates. If the inventory ever needs history, that design note justifies its own migration.

## Testing Philosophy

### Top-k goldens

Synthetic inventories (5–12 fake services with overlapping nouns: two pricing-ish services, checkout adjacent to cart) plus questions with known starting services. Assert the correct service lands in the top-k (k pinned per golden, usually 3) and every hint carries a firing reason. Adversarial cases: same table name in two services (both hinted, disambiguation reason recorded), no signal at all (empty hints, blind behavior preserved), kind prior with and without investigation refs.

### Hinted == unhinted

Same evidence need, both paths, byte-equal `EvidenceResult` entries when nothing truncates. Truncating pulls pin the weaker guarantee: hinted-service rows survive preferentially, so the suite asserts the known answer stays on the hinted page. These suites together prove R3+R4: hints buy performance, never correctness.

### Replay and isolation

Same frame plus same inventory hash replays byte-equal rankings. Tenant-scoped inventory slices never merge: identical service names under two tenants rank within their own inventory only.

### Contract and benchmark hookup

`assert_repo_guiding_port_contract` with a scripted fake (canned ranking) and a record-replay fake (deterministic ranker over fixture inventories). The estate benchmark consumes the agent directly for hint-hit rate and consumes both gateway paths for the equality suites.

## Documentation Plan

### `docs/design/repo-guiding-agent.md`

This document. The agent contract, the gateway seam, and the measurement story live here and nowhere else.

### Forward pointers (no rewrites)

- C02 turn-loop note: planner step-zero call when that slice lands (no turn-row change).
- C04 gateway work: `scope_hints` field, hint-ordered fan-out, and the equality suites when the gateway slice lands.
- `docs/plans/recommendations.log`: design `PLANNED` now, `IMPLEMENTED` with gate counts at build.

### `docs/architecture/component-build-map.md` changes

None. The router is pre-reasoning orchestration over existing seams (C08 frames in, C04 pulls out); it adds no component edge. If the LLM rerank lands, it consumes the Phase 0 port — still no map change.

## Risks / Trade-offs

### Name overlap makes top-1 a lie

Several estate services share noun space (`pricing-service` vs `shoppremiums-service`, checkout-adjacent carts). Mitigation: the contract promises top-k, never top-1, and reasons make every ranking auditable. A golden pins the ambiguous cases so drift shows up as test failure, not production mystery.

### Inventory staleness is silent by default

A static snapshot rots as services rename and merge. Mitigation: content-hash version logged on every route call and asserted in goldens; the benchmark re-hashes the snapshot per run and fails loudly on unexpected change. History (and therefore a table) waits until staleness actually bites.

### Expansion can still burn budget on adversarial misses

A fully wrong hint plus a hard question spends consult order, never coverage: the consulted set is identical either way, so the worst case equals today's cost, never exceeds it. The hint-hit rate tells us whether R6 is worth building.

### Deterministic signals plateau

Closed signals may top out below the top-k bar on real questions. Mitigation: that outcome is designed in — the benchmark measures it, R6 names the response, and the port shape means the upgrade swaps an implementation, not the contract.
