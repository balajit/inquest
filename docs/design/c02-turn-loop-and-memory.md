# Design: C02 turn loop and two-region memory

Slice 3 of the C02 reasoning core: the agent-led turn loop with budgets, halt doctrine, and idempotent replay, plus planner-state and claim persistence behind two memory trust regions. Builds on slice 1 (values + ports) and slice 2 (deterministic compiler).

## Context

C02 is the agent-led path of the investigation platform: the agent drives, evidence and memory serve its turns, and a secondary proof path later ascertains how much of the output can be proved. Slices 1–2 landed the value types, the four ports (`ProviderPort`, `ContextCompilerPort`, `MemoryPort`, stubbed `ClaimVerificationPort`), and the deterministic compiler with cross-family dedup, positional ranking, and explicit absences. The loop service, persistence, and memory write path are unbuilt. Conventions in force: closed vocabularies, frozen Pydantic models, tenant asserted on every row, decorations plus log lines at every boundary, no `Any` in owned code, no in-memory store in `src`, investigation-chain tables with RLS.

## References

- `docs/architecture/component-build-map.md` — C02 row (turn loop, planner, memory, context compiler, provider adapters; Kind-B; no compiled-context cache) and Wave C ordering. One sentence each: defines what C02 owns and what C04/C11 provide.
- `docs/plans/build-blueprint.md` — resiliency doctrine (typed reasoning failures halt the turn), caching refusals (compiled context, prompt-safety outcomes), per-phase gates.
- `docs/reference/DES-problem-frame-context-v1.0.md` — pre-reasoning contracts (frozen version-pinned frame, bounded ordered provenance-labeled context bundle, "model must say so, not infer"). The loop consumes the frame by reference; assembly stays C08-side.
- `components/c04-evidence-gateway/` and `components/c11-profile/` — evidence pull and grant/scope ports the loop calls. Existing, reviewed, no changes.
- Recommendations ledger, sessions on cross-family dedup ownership and per-family internal dedup — the loop inherits the compiler's merged order and never re-ranks.

## Goals / Non-Goals

- Turn loop executes the closed action vocabulary through ports with turn/token/time budgets enforced via the ledger.
- Typed provider failures halt loudly with `error_kind` recorded; malformed model proposals refuse-and-continue, never halt.
- Two memory regions with divergent trust: loop-owned planner strategy, agent-owned working judgment plus immutable transcript.
- Every turn and draft carries provability status; claims cite banked rows only.
- Idempotent replay: same turn resubmitted returns the recorded outcome, duplicates impossible.
- Non-goals: model selection and prompt wording (provider stays scripted); relevance ranking (deferred to the loop slice after live proof); verification verdicts (downstream proof path); C08 intake framing; any edge surface.

## Decisions

### D1: Two paths, one loop

The agent-led path (this design) drives; the proof path ascertains. The loop's job on the proof side is discipline, not verdicts: citation-only claims, orientation flagged, misses explicit, provability accounted. Rejected: loop-run verification (belongs to C03 with certificates) and unverified free-text claims (breaks the proof path's input contract).

### D2: Closed action loop over ports

Each turn: compile context (slice-2 compiler) → provider call → parse action → execute through the owning port (C04 retrieve, `MemoryPort.write`, claim persist, or abstain) → record turn + memory → budget check. Rejected: model-emitted tool JSON executed without parsing (untyped side effects) and loop-side prompt construction beyond the closed envelope (prompt wording is out of scope).

### D3: Budgets enforced, halt doctrine split two ways

Turn, token, and time budgets halt the run with `done` set when exhausted — normal termination, recorded. Typed provider failures (`timeout`, `rate-limited`, `unavailable`, `auth_failed`) raise through the loop, recorded with `error_kind`, drafting nothing — infra failure never disguises as reasoning. Malformed model proposals take the third path: refuse-and-continue (turn recorded with reason, run proceeds), because a confused model is an expected event, not an infra fault. Rejected: fail-the-run on malformed proposals (a single bad JSON shape would kill good runs) and silent coercion (rewriting the agent's proposal without record).

### D4: One claim per turn

`TurnResult.claim` stays singular; `claim_draft` carries `uq_claim_tenant_investigation_turn`. Multi-finding turns hold surplus findings as open hypotheses and draft across subsequent turns; genuinely compound single judgments use `partial`. Rejected: claim_index batching (ordering semantics, partial-batch failure modes, set-replay complexity) — taxed every turn for an exceptional case, and it breaks C03's 1:1 claim↔turn audit trail. Escape hatch (drop one unique constraint) is a small migration if live runs prove otherwise.

### D5: Idempotency on two keys

Turns carry the natural key `(tenant_id, investigation_id, turn_index)` and a derived `turn_key` (`investigation_id:turn_index`). Same turn resubmitted → conflict → recorded outcome returned, nothing re-executes. Rejected: natural key only (callers that don't track turn numbers, e.g. orchestrator retries, need the explicit key) and explicit key only (loses the structural replay invariant).

### D6: Two memory regions, divergent trust

`reasoning_memory` keyed entries serve both regions with no new table. `planner` holds evidence strategy (`agenda` with `for: [hypothesis ids]`, `visited_refs`, `provability` counts, `focus_terms`, `last_turn_summary`, `v`). `working` holds the hypothesis set plus immutable per-turn transcript entries. Trust split: loop owns bookkeeping keys and identity stamping; the model proposes agenda/focus/summary and full working sets under shape/size validation; forbidden keys are stripped, dangling agenda `for` ids refused, oversize handled per D8. Rejected: single shared region (one trust rule cannot serve both strategy exactness and judgment accumulation) and model-writable bookkeeping (destroys auditability of provability counts).

### D7: Transcript preserves the conversation

`working:turn:{i}` entries hold the full agent completion text to a 4 KB per-turn ceiling: immutable, never pruned, idempotent by natural key. Size is bounded by construction (`max_turns` × ceiling). The hypothesis set is the lossy index; the transcript is the lossless layer that makes pruning safe. Rejected: storing only parsed fields (loses agent voice and audit detail) and unbounded text (budget discipline is architectural, not editorial).

### D8: Confidence mapping and prune policy

The prompt grammar demands `low`/`medium`/`high`; the loop tolerantly maps agent expressions — numeric `< 0.4 → low`, `0.4–0.7 → medium`, `> 0.7 → high` (boundaries inclusive upward, pinned by tests), word map fallback (certain/confident→high, likely/moderate→medium, uncertain/guess→low). Unparseable confidence refuses that hypothesis record (not the whole proposal) with the literal logged; both `confidence` and `confidence_raw` persist. Oversize working writes prune deterministically under policy `priority-v1` (`open` > `supported` > `superseded` > `refuted`-tombstoned with statement dropped, newest `updated_turn` wins within tier), always recorded in the turn note with the policy version. Refusal survives only for the unmanageable single-record-over-ceiling case. Rejected: silent defaults for confidence (manufactures strength) and silent pruning (forgets theories without record).

### D9: Regions connect through shared refs, derived at compile time

Agenda items cite hypothesis ids; hypotheses cite banked rows; pulls record refs; claims cite rows — the chain hypothesis→agenda→pull→row→claim is walkable both ways, maintained by the loop (which sees all four), which validates linkage but never judges content. Cross-region views (hypothesis with linked agenda state) compute in the compiler from live planner state; nothing is stored twice, so nothing can drift. Working sections render after evidence groups, before absences, `citable=False`. Rejected: stored cross-references (dual-write inconsistency) and loop-side status promotion (judgment belongs to the agent).

### D10: Uniform section labels (decided, slice 2 follow-up)

`label = first.ref` verbatim for every family — no family-conditional split. Display and identity stop sharing logic; the merge key alone understands ref structure. Recorded here because the compiler change lands with this slice's tests.

### D11: Catalog vocabulary (decided, implemented)

Evidence family `CATALOG` replaced `UNIVERSE` (Option B full sweep: enum, runtime subdomain, migration `0004`, route `/v1/catalog/capture`). `system="catalog"` in C11 scope stays untouched — same concept from the scope side, documented as convergent. No action in this design beyond using the final names throughout.

## Data Storage

Investigations chain, RLS `{table}_tenant_isolation` on `app.tenant_id`, `id UUID PK default uuid4`, `created_at`/`updated_at` server defaults. Migration `0005` (after catalog `0004`); no dual-schema readers.

`reasoning_turn`: tenant_id String(128) indexed; investigation_id String(128); turn_index Integer; frame_id String(128); frame_version String(64); action String(16); done Boolean default false; note Text default ""; error_kind String(32) nullable; tokens_used BigInteger default 0; turn_key String(64) derived as `investigation_id:turn_index`. Constraints: `uq_turn_tenant_investigation_turn` (tenant_id, investigation_id, turn_index); `uq_turn_tenant_turn` (tenant_id, turn_key).

`reasoning_memory`: tenant_id String(128) indexed; investigation_id String(128); key String(128) (`planner`, `working`, `working:turn:{i}`); payload Text default `"{}"` (JSON, closed vocabularies per D6–D8). Constraint: `uq_memory_tenant_investigation_key` (tenant_id, investigation_id, key); upsert on conflict.

`claim_draft`: tenant_id String(128) indexed; investigation_id String(128); turn_index Integer; statement Text; citations JSON default `[]` (`[{source, datasource_id, ref}]`, banked only); orientation_only Boolean default false; provability String(16). Constraint: `uq_claim_tenant_investigation_turn` (tenant_id, investigation_id, turn_index) — D4.

## Data Structures

Input/output schemas are separate models, never shared. `WorkingHypothesis`: id, statement, confidence (`low/medium/high`), confidence_raw, citations (`tuple[ClaimCitation, ...]`), status (`open/supported/refuted/superseded`), superseded_by String default "", updated_turn Integer. `AgendaItem`: item String, for tuple[String, ...] default (). `CompileRequest` gains `working: tuple[WorkingHypothesis, ...] = ()`. `WRITE_MEMORY` proposals gain `region: "planner" | "working"`. Turn/result/claim shapes per slice 1, unchanged except the compiler's `absences` and `merged` fields (landed slice 2).

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `ProviderPort` | `complete(prompt) → ProviderCompletion` | Scripted in this slice; typed failures halt |
| `ContextCompilerPort` | `compile(request) → CompiledContext` | Slice 2, plus working-section rendering |
| `MemoryPort` | `read(tenant, investigation)`, `write(entry)` | Implemented by `DbMemoryStore` over sessions this slice |
| `ClaimVerificationPort` | `verify(request)` | Stubbed; always `UNVERIFIABLE` until C03 |
| Builder | `build_reasoning_services(...) → ReasoningServices` | Wires loop + compiler + stores |

Errors: provider failures typed (`timeout`, `rate-limited`, `unavailable`, `auth_failed`); validation refusals recorded, never raised; unknown action fails the turn loud (closed vocabulary violation is a bug, not a model behavior).

## Implementation Detail

Assembly order: values deltas (`model.py`) → compiler amendment (working sections) → repositories/stores → loop service → builder → tests → docs tick. `ReasoningServices` extends the slice-2 builder return (compiler service plus loop service plus stores). Settings unchanged (`INQUEST_REASONING_`, ceilings only). No background tasks; no outbound clients beyond the provider seam (scripted).

```mermaid
graph TD
    LOOP[Turn loop] --> C4[C04 evidence gateway]
    LOOP --> MEM[MemoryPort → DbMemoryStore]
    LOOP --> PROV[ProviderPort — scripted]
    LOOP --> COMP[Compiler + working sections]
    LOOP --> C11[C11 profile + grants]
    LOOP -.-> C03[C03 verification — stubbed]
    LOOP -.-> C01[C01 orchestration — future caller]
```

## Migrations

`0005_reasoning_turn_memory_claims.py` creates the three tables with constraints, indexes, and RLS policies in one revision chained on `0004`. Downgrade drops policies then tables. No dual-schema readers; models and migration agree exactly (offline SQL test asserts the create/policy strings).

## Testing Philosophy

- Core: golden unit tests for validation rules (confidence boundaries `0.4`/`0.7`, word map, tombstoning, prune recording), merge/dedup behavior, and replay identity (same turn twice → one row, recorded outcome).
- Contract: existing four port contracts plus loop-behavior tests against scripted provider/memory (budgets stop, halt loud, abstain on empty).
- Replay: idempotency tests resubmit executed turns and assert single rows and identical results.
- Durable: migration upgrade test plus RLS predicate tests (cross-tenant reads denied).
- Edge: none in this slice (no routes).

## Documentation Plan

- Component README: tick slice 3 landed, persistence section filled (this replaces the slice-2 placeholder).
- This design doc and the three REQs stay as the decision record; ledger gets the IMPLEMENTED entry.
- Build map untouched (dependency structure unaffected).

## Risks / Trade-offs

### Single-claim pacing under multi-finding turns

**Risk:** A turn surfacing two independent findings drafts one and defers one, costing a turn per extra finding against `max_turns`. **Mitigation:** surplus findings wait as open hypotheses plus agenda items (the designed path, tested); genuinely compound single judgments use `partial`; dropping one unique constraint is a small migration if live runs prove systematic multi-finding turns.

### Confidence bucketing coarseness

**Risk:** `0.69` vs `0.71` straddle medium/high on noise, and the word map misreads hedged phrasing. **Mitigation:** `confidence_raw` preserves the literal for audit and future recalibration; thresholds are pinned by tests so drift is visible, not silent.

### Stub drift before C03 lands

**Risk:** `ClaimVerificationPort` shapes evolve in the loop while the real C03 implementation arrives later against a stale contract. **Mitigation:** the deferred-verifier contract test pins the port shape in CI; any loop-side change that breaks it fails loudly at build time.

### Transcript storage growth

**Risk:** Full completion text per turn grows the memory table faster than distilled summaries would. **Mitigation:** bounded by construction (`max_turns` × 4 KB ceiling); transcript is the audit trail that justifies the prune policy — the cost is the point.

## Accessibility

No user-facing surface in this slice. Turn `note` fields stay machine-readable for future surfaces; no help text, cues, or keyboard concerns apply.
