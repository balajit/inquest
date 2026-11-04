# Design: C08 intake and triage

Slice 1 of C08: values and ports for deterministic intake. The frame pipeline (kind, fingerprint, references, lookup carve-outs), persistence, and batch intake follow in later slices; vocabulary derivation is a recorded follow-up, not this build.

## Context

C02 consumes frames by reference and never assembles them. C11 owns profiles, grants, and the `DispatchIntent` shape ("validated desire to run; orchestration owns what happens next"). C04 evidence and C06 catalog serve live pulls once a run exists. C08 is the front door: problem text in, framed job plus dispatch intent out, everything deterministic. Conventions in force: closed vocabularies, frozen Pydantic models, tenant asserted on every row, no `Any` in owned code, no in-memory stores in `src`.

## References

- `docs/architecture/component-build-map.md` — C08 row (fingerprinting, batch intake, job kinds, disposition; Kind-B; investigations DB batches/jobs) and the C08/C01 cycle note (C08 defines intake service ports first).
- `docs/reference/DES-problem-frame-context-v1.0.md` — pre-reasoning contracts: frame authority, kind carve-outs, precision-ordered reference extraction, strict by-ID lookup banked through evidence.
- `docs/plans/build-blueprint.md` — idempotency on every mutation (replays return recorded outcomes), Kind-B persistence rules.
- `components/c02-reasoning/` — the frame consumer; `TurnRequest` carries `frame_id` plus `frame_version` as opaque refs.

## Goals / Non-Goals

- Accept one problem per call with an idempotency key; repeat submissions return recorded rows.
- Fingerprint deterministically (normalized text plus tenant) so identical problems share a frame.
- Frame every problem with a closed kind vocabulary; investigation-UUID references route to lookup regardless of incident-like nouns.
- Triage each problem to exactly one job with a disposition (`accepted`, `duplicate`, `rejected` with reason).
- Attach one validated dispatch intent per accepted job, shaped for the sketched orchestration seam.
- Non-goals: batch intake (see `docs/design/c08-batch-intake.md`), vocabulary derivation from checkouts (follow-up), verification semantics, any orchestration execution (C01 owns it), edge surfaces.

## Decisions

### D1: One problem per call, content-derived replay

`IntakePort.accept` takes a single problem and returns the recorded job on replay — the submission key is the frame itself (`submission_key = frame_id`), so natural keys are `(tenant_id, submission_key)` for jobs, `(tenant_id, fingerprint)` for frames. No caller-supplied replay key exists; same tenant plus same normalized text is definitionally the same submission. Rejected: caller-supplied idempotency keys (one shared name across six replay domains created log and grep confusion; derivation from input structure removes the class) and bulk accept in slice 1 (ordering, partial-failure, and per-item replay semantics multiply the contract; the envelope layers on later without touching this path).

### D2: Frames are frozen values owned by C08

`ProblemFrame` carries `frame_id` (deterministic `frm_` + fingerprint prefix), `version` pin (`v1`, the frame-schema version, not a counter), kind, fingerprint, and entity references. Frames live in their own table (approved); C02 references them opaquely. Rejected: embedding the frame in the job row (duplicates it per retry and denies C03 a stable verification target) and C02-owned frames (intake owns pre-reasoning by boundary).

### D3: Kind is decided, never inferred

`JobKind` is closed: `incident`, `lookup`, `meta_investigation`. The lookup carve-out (investigation-UUID present) outranks all incident heuristics — nouns can never outvote an ID. Rejected: scores, confidences, or shape hints on kind (the DES frame-authority rule; heuristics propose nothing at this layer).

### D4: References are closed and minimal

`FrameReference` carries `kind` (`investigation` or `term`) plus `value`. Precision order and vocabulary-backed kinds arrive with the vocabulary follow-up, designed in `docs/design/c08-vocabulary-derivation.md`, not here. Rejected: free-form reference dicts (untestable extraction later) and importing the full DES reference taxonomy before the extractor exists to produce it.

### D5: Disposition is a verdict with a reason

Every job lands `accepted` or `rejected` with a reason; `duplicate` with `duplicate_of_job_id` stays in the closed vocabulary for the batch envelope later (`docs/design/c08-batch-intake.md` activates both: intra-batch repeats record `duplicate` rows pointing at the first item's job). Under content-derived replay, resubmission returns the recorded job — same content cannot fork a duplicate row. Near-duplicates are out of scope (byte-level fingerprint only — similarity is judgment, not intake). Rejected: silent dedup without a recorded verdict (operators must see *why* no work started).

### D6: C08 mints the investigation id

On accept, C08 mints `investigation_id` (uuid4) and stamps it on the job; replays return the recorded one. C01 later orchestrates *within* that scope and C02 turns already expect it. Rejected: orchestrator-minted ids (intake could not be idempotent end-to-end before C01 exists) and caller-supplied ids (collision and tenant-escape surface).

### D7: The C01 seam is sketched, not built

`RunDispatchPort.submit(intent) -> accepted` is defined here with a scripted fake; C01 implements it later. The intent carries `dispatch_key = frame_id`, never a caller input; an optional caller template overrides action, target, capability, resource, and probe while the kind table fills the gaps. Intake validates the intent read-only against C11 (active profile plus permitting grant), records the validated `DispatchIntent` JSON on the job row at accept time, and submits best-effort through the seam so the wiring never changes when C01 lands. Rejected validation lands the job `rejected` with the machine-readable cause; resubmission of a rejected job revalidates and heals the same row in place. Rejected: C08 executing anything (orchestration owns execution) and unshaped handoffs (dicts across the boundary).

## Intake mechanics, worked reference

The four deterministic mechanics below elaborate D1–D4. Same input always yields the same output; examples use tenant `t` and the shop catalog (`orders`, `product`).

### Carve-outs

Kind is decided exceptions-first, and the exceptions always win. Nouns lie: `"orders:28000 is missing, checkout 500s"` is an incident, but `"what did investigation 7f3a9c1e conclude about orders:28000?"` mentions the same nouns while asking about a past run. Procedure: (1) an investigation/run UUID in the text forces `lookup`, full stop — nothing else is consulted; (2) platform-subject text without a UUID forces `meta_investigation`; (3) otherwise `incident`, which is the default, not a diagnosis. Carve-outs are absolute, never scored — that absoluteness is what makes kind safe to route on without second-guessing downstream.

### Fingerprinting

`frame_id` is `frm_` plus 16 hex chars of `sha256(tenant + "\0" + normalized)`, where normalization is NFKC, whitespace-collapse, strip, lowercase. The `\0` separator keeps the tenant/text boundary unambiguous. Identical tenant plus identical normalized text is definitionally the same problem: resubmission returns the recorded frame, job, and intent with zero new rows, and cross-tenant merges are impossible by construction since the tenant is in the hash. Fingerprinting is equality, not similarity — rewordings open new frames. Near-duplicate detection is judgment and belongs downstream; exact-resubmission idempotency (retries, double-clicks, orchestrator replays) is fully covered.

### Reference extraction, precision order

Mentions resolve most-discriminating-first, and claimed text is never reinterpreted downward: (1) investigation UUIDs (match almost nothing by accident; also feeds the lookup carve-out); (2) `table:pk` shapes such as `orders:28000`; (3) bare identifier-shaped tokens (table names, column-flavored tokens, numerics) as low-precision `term` entries that never route alone. Unmatched prose is dropped — extraction is allowlist-based, so English words never become false references. Example: `"investigation 7f3a9c1e said orders:28000 is missing, check offer_id"` yields `[{investigation, 7f3a9c1e}, {term, orders:28000}, {term, offer_id}]` and kind `lookup`. Extraction does not resolve, rank, or verify — unresolvable refs are recorded as data, not failure.

### Lookup banking

A lookup's referenced rows enter the current investigation as first-class citable evidence, banked through the normal evidence path — never pasted as context text, which would create unverifiable ghosts outside grant checks, tenant scoping, and the query bank. The lookup service loads the referenced run's claims, re-pulls each cited ref through the evidence gateway *as the current tenant*, and returns banked rows plus explicit per-ref absences. A leaked or cross-tenant UUID yields zero rows under the tenant predicate and records absence instead of an inference; a deleted row does the same. The model must say so, not guess. Each run's citations stand on rows pulled as itself, in its own scope, at its own time — the past informs, only the present testifies. Lookup misses (unresolvable run, denied rows, gone data) surface as `absence:*` sections downstream, never silent gaps.

### Composition

`"what did investigation 7f3a…c9 conclude about the missing orders:28000?"` (tenant `t`): normalize plus fingerprint (new frame, or recorded replay); extract references precision-first; carve out to `lookup` on the UUID; bank the old run's cited rows as `t`; triage to one job with a dispatch intent. C02's first turn reads the frame by reference — a `lookup` frame routes to run-lookup and the nouns in it cannot outvote the route.

## Data Storage

Investigations chain, tenant RLS, `created_at`/`updated_at` server defaults (migrations `0006` then per-type key rename `0007`, after C02's `0005`; no dual-schema readers):

`intake_frame`: `frame_id` String(64) unique per tenant via `uq_frame_tenant_frame`; `tenant_id` String(128) indexed; `version` String(16); `fingerprint` String(64); `kind` String(16); `references` JSON default `[]` (`[{kind, value}]`); `problem_excerpt` Text (bounded, first 500 chars — the full text lives with the caller, never stored).

`intake_job`: `id` UUID PK; `tenant_id` indexed; `investigation_id` String(64) unique per tenant (`uq_job_tenant_investigation`); `frame_id` String(64) (reference by value, no cross-table FK per house convention); `kind` String(16); `disposition` String(16); `reason` Text default `""`; `duplicate_of_job_id` UUID nullable (reserved for batch); `submission_key` String(64) with `uq_job_tenant_submission`, derived as `frame_id`; `dispatch_intent` JSON nullable (the validated intent as stored dict, deferred); `created_at`, `updated_at`.

## Data Structures

Input and output schemas are separate models, never shared. `IntakeRequest{tenant_id, problem}` in; `IntakeJob{...job row fields as values, submission_key}` out. `ProblemFrame` frozen as above. `RunDispatchResult{accepted, note}` answers the sketched seam. No shared request/response shapes with C01, C02, or C04. No two types share a replay-key name: `submission_key` (intake), `dispatch_key` (dispatch), `turn_key` (reasoning), `outbox_key` (foundation).

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `IntakePort` | `accept(request) -> IntakeJob` | Slice 2 implements; deterministic, fail-closed on validation |
| `RunDispatchPort` | `submit(intent: DispatchIntent) -> RunDispatchResult` | Sketched; scripted fake until C01 |

Builders land with services (`build_intake_services`). No routes, no CLI in this component.

## Implementation Detail

Assembly order: values plus ports (this slice) → frame pipeline (kind carve-outs, fingerprint, reference extraction, lookup banking) → persistence plus disposition → determinism proofs. The fingerprint rule: NFKC-normalize, collapse whitespace, lowercase, `sha256(tenant + "\\0" + normalized)`; `frame_id` is `frm_` plus the first 16 hex chars.

```mermaid
graph TD
    P[Problem text] --> I[IntakePort.accept]
    I --> F[ProblemFrame frozen]
    F --> J[IntakeJob + disposition]
    J --> D[DispatchIntent recorded]
    D -.-> C01[C01 RunDispatchPort — stubbed]
    F --> C02[C02 first turn reads frame by ref]
```

## Migrations

`0006_intake_frame_and_job.py` creates both tables with constraints, indexes, and RLS policies; downgrade drops policies then tables. Slice 3. `0007_per_type_replay_keys.py` renames `intake_job` to `submission_key` (`uq_job_tenant_submission`); downgrade renames back.

## Testing Philosophy

- Core: golden fingerprint vectors (whitespace/case/unicode variants pin the normalization), kind carve-out idempotency (UUID-bearing text always `lookup`), replay identity (same request twice, one job row).
- Contract: port shapes with scripted fakes; the C01 seam shape asserted so C01 cannot drift it later.
- Durable: migration upgrade SQL plus RLS predicates; duplicate and cross-tenant isolation.
- Replay: resubmission returns recorded frame, job, and intent without new rows.
- No live backends: frame building needs only text plus profile. First slice with no Docker requirement.

## Documentation Plan

- Component README: boundary contract updated per slice (owns intake framing and triage; does-not-own reasoning, orchestration, verification).
- This design doc plus REQ-intake-001/002 stay as the decision record; ledger gets the IMPLEMENTED entry on landing.
- Build map untouched (dependency structure unchanged).

## Risks / Trade-offs

### Fingerprint near-duplicates slip through

**Risk:** Byte-level fingerprinting treats trivially reworded problems as distinct investigations. **Mitigation:** Explicit non-goal; duplicate *detection* is judgment and belongs downstream, while exact-resubmission idempotency (retries, double-clicks, orchestrator replays) is fully covered.

### Vocabulary-shaped references arrive later

**Risk:** `term` references are coarse until vocabulary derivation lands, limiting early frame precision. **Mitigation:** Recorded follow-up with its own design doc (`docs/design/c08-vocabulary-derivation.md`); the lookup carve-out (the load-bearing route) needs no vocabulary.

### Problem text is not stored

**Risk:** Debugging a frame without its source text. **Mitigation:** Deliberate — investigation inputs may carry secrets; the 500-char excerpt plus fingerprint suffices for operators, and the loop recompiles live context per turn anyway.

## Accessibility

No user-facing surface in this component. Disposition reasons and validation errors are machine-readable strings for future surfaces.
