# Design: C08 batch intake

Follow-up to C08 intake and triage. `IntakePort.accept` stays one problem per call; a batch envelope arrives around it: one tenant, an ordered item list, per-item dispositions in input order, semantic refusals recorded per item, intra-batch exact repeats recorded as `duplicate` with `duplicate_of_job_id`, and whole-batch resubmission returning recorded rows with zero new rows. No new tables, no migration, no orchestration semantics in this design.

## Context

C08 accepts one problem per call by D1 of the intake-and-triage design, with content-derived replay: resubmission returns the recorded job and same content cannot fork a row. Two pieces were explicitly reserved for the batch envelope: the `duplicate` disposition and the `duplicate_of_job_id` column, both present in the closed vocabulary and schema but never written. Incident storms, operator backfill, and (later) C01 fan-out all need multi-problem submission with three guarantees operators asked for: results in input order, partial failure that records per-item verdicts instead of aborting, and per-item replay so retrying a batch never forks rows.

Everything the envelope needs already exists. The submission key is the frame id with a per-tenant unique constraint, so per-item identity is content-derived without any batch-level key. Intent-validation refusals already record `rejected` rows instead of raising, and dispatch submit is already best-effort, so the only failures that raise out of `accept` are envelope violations (empty identity, over-limit text) — fail-closed before any row. The batch design therefore adds orchestration over `accept`, not a second accept path.

No `docs/dev/architecture.md` exists in the project. The architecture record is `docs/architecture/component-build-map.md`, whose C08 row already lists batches and jobs in the investigations database; this design adds no new dependency edges (see the component-build-map note under Documentation Plan).

## References

- `docs/design/c08-intake-and-triage.md` — The C08 contract this design extends: D1 one-problem-per-call with content-derived replay, the `intake_job` row shape with `duplicate_of_job_id` reserved for batch, and the risks section recording batch intake as a follow-up with its own design doc, which is this document.
- `docs/design/c08-vocabulary-derivation.md` — The prior follow-up pattern this design mirrors: separate values, separate tests, frame Replay stability across versions, no live backends, no schema change beyond what already exists.
- `src/inquest/intake/model.py` — `IntakePort.accept` (frozen single-accept contract), `IntakeRequest`, `IntakeJob`, `JobDisposition` with the unused `duplicate` member.
- `src/inquest/intake/accept.py` — Current accept order (fingerprint, replay check, frame store, intent validation, best-effort submit) and `IntakeValidationError`, the fail-closed envelope exception this design reuses without widening.
- `src/inquest/intake/persistence/repositories.py` — `DbJobStore.create` and `get_by_submission_key`, the two store calls the duplicate path reuses; no new queries needed.
- `src/inquest/intake/config.py` — `IntakeConfig` ceilings, which gain one batch bound.
- `tests/doubles/intake_ports.py` — `ScriptedIntake` and `assert_intake_port_contract`, the fake and contract the batch fake and contract mirror.

## Goals / Non-Goals

**Goals:**

- Batch envelope: one tenant, one ordered item list, one result with per-item jobs in input order.
- Partial failure: semantic refusals (unknown profile, no grant, no capability) record `rejected` rows per item through the existing accept path; the batch completes and reports every verdict.
- Per-item replay: resubmitting a batch returns recorded jobs — accepted, rejected, and duplicate rows alike — with zero new rows.
- Intra-batch duplicates: exact repeats within one envelope record `duplicate` rows pointing at the first item's job via `duplicate_of_job_id`, activating the reserved disposition and column.
- Fail-closed envelope validation with zero rows written: bad tenant, empty or oversize envelopes, item shape violations, and tenant mismatches raise before any I/O.
- No schema change, no migration, no new outbound clients, no behavior change to single `accept`.

**Non-Goals:**

- Cross-tenant batches — one envelope, one tenant; item tenants must match the envelope or the envelope refuses.
- Similarity or near-duplicate detection — byte-level fingerprint equality only, per D1; rewordings are distinct items even inside one batch.
- Concurrent item processing — sequential by design (see B5).
- Batch-level idempotency keys or a batch row — identity stays per-item content keys; there is nothing to persist about the envelope itself.
- Consuming non-accepted jobs downstream — duplicate rows mint an inert investigation scope that is never validated, never submitted, and never read by lookup.
- New CLI, routes, or TUI surfaces.

**Requirements:**

- REQ-batch-001: The envelope carries one tenant and 1..`max_batch_items` items in order; the result carries one job per item in input order. Envelope violations raise `IntakeValidationError` with zero rows written.
- REQ-batch-002: An item whose normalized fingerprint repeats an earlier item in the same envelope records `duplicate` with `duplicate_of_job_id` set to the first item's job; resubmitting the envelope returns all recorded rows with zero new rows.

## Decisions

### B1: A separate batch port; single `accept` frozen

```python
# src/inquest/intake/model.py (new values and port)
class BatchIntakeRequest(BaseModel):
    """One batch ask. A tenant plus its ordered items, nothing else."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    items: tuple[IntakeRequest, ...] = Field(
        min_length=1, description="Ordered items; each item tenant must match."
    )


class BatchIntakeResult(BaseModel):
    """One batch answer. Jobs in input order; counts derived, never stored."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    jobs: tuple[IntakeJob, ...] = Field(description="One job per item, in input order.")


@runtime_checkable
class BatchIntakePort(Protocol):
    """Accept batches. Deterministic: same envelope, same recorded jobs."""

    async def accept_batch(self, request: BatchIntakeRequest) -> BatchIntakeResult:
        """Validate the envelope, then accept each item in order."""
        ...
```

`IntakePort` keeps exactly one method, so every existing implementation and fake still satisfies it and `assert_intake_port_contract` stays untouched. `IntakeService` implements `accept_batch` and therefore satisfies `BatchIntakePort` structurally — no adapter, no second service class. Rejected: adding `accept_batch` to `IntakePort` (breaks `isinstance` for every existing consumer fake) and a standalone batch service wrapping `IntakePort` (the duplicate-row write needs the job store anyway, so the split buys a seam with no second implementation).

### B2: Two passes — pure validate-and-plan, then sequential accept

Pass one is pure: envelope tenant non-empty, `1 <= len(items) <= max_batch_items`, every item problem non-empty and within `max_problem_chars`, every item tenant equal to the envelope tenant. Any violation raises `IntakeValidationError` before any I/O, so envelope failures always leave zero rows. Pass one also runs the pure planner:

```python
# src/inquest/intake/accept.py (new pure helper)
def plan_batch(tenant_id: str, problems: list[str]) -> tuple[list[int], dict[int, int]]:
    """First-seen indices plus repeat-to-first map over normalized fingerprints.

    Pure: fingerprint equality only, no I/O, deterministic for identical input order.
    """
```

`plan_batch` returns the first-seen item indices and a repeat-index-to-first-index map. It is unit-testable without stores and pins the duplicate semantics independently of the service. Pass two walks items in input order: first-seen items go through the unchanged `accept` path (including its own replay check against previously recorded frames), and repeats go through the duplicate path in B4. Results slot into input positions, so ordering holds regardless of which items replay, refuse, or duplicate.

### B3: Partial failure means recorded verdicts, never mid-batch raises

Semantic refusals already record `rejected` rows inside `accept` (unknown profile, no grant, no capability, no subjects) without raising, and dispatch submit is already best-effort — so pass two never raises for per-item semantics. A batch mixing an accepted incident, a rejected lookup, and a duplicate returns all three verdicts in order. The only raises out of `accept_batch` are envelope violations from pass one (zero rows written) and fail-closed vocabulary-ceiling violations, which surface exactly as they do for single accepts. Rejected: collecting the first error and aborting (destroys the partial-failure guarantee operators asked for) and recording envelope violations as rows (there is no content to key them on, and fail-closed means fail-closed).

### B4: Repeats record `duplicate` rows with deterministic keys

A repeat item needs no new frame, no profile resolution, no intent, and no submit — its verdict is fully determined by the first item's recorded job, which is in memory from pass two. The duplicate row carries its own `job_id`, the shared `frame_id` and `kind`, a fresh minted investigation scope that is never dispatched, `duplicate_of_job_id` set to the first job, and a reason naming the original job. The submission key is `f"{frame_id}:dup{n}"` where `n` is the occurrence count of that frame among items up to and including the repeat — deterministic for identical envelopes, which makes whole-batch resubmission replay-stable: the duplicate path checks `get_by_submission_key` first and returns the recorded row.

```python
# src/inquest/intake/persistence/repositories.py (one new store method)
async def record_duplicate(
    self,
    tenant_id: str,
    job_id: uuid.UUID,
    investigation_id: str,
    frame_id: str,
    kind: JobKind,
    duplicate_of_job_id: uuid.UUID,
    submission_key: str,
) -> IntakeJob: ...
```

No schema change: `duplicate_of_job_id` is already nullable, both unique constraints still hold (dup keys and minted scopes are unique by construction), and the migration SQL pins are unaffected. The submission-key space therefore has two documented forms — `frame_id` for first-seen items, `frame_id:dup{n}` for repeats — and single-accept code never emits or reads the second form. The minted-but-inert investigation scope on duplicate rows is deliberate: disposition `duplicate` jobs never enter intent validation or dispatch, so no consumer can start work under them; lookup reads claims by investigation id, and nothing ever writes claims under a duplicate scope.

### B5: Sequential processing with a bounded envelope

Pass two is a plain in-order loop over `self.accept` and the duplicate path — no task groups, no gather. Two reasons: concurrent frame and job creation would race the per-tenant unique constraints under identical fingerprints, turning deterministic replays into constraint-violation retries; and dispatch submit order would go nondeterministic, breaking the input-order result contract under any future submit observer. Latency scales with items times single-accept cost, bounded by the envelope ceiling:

`IntakeConfig` gains `max_batch_items: int = Field(default=50, ge=1, description="Item ceiling; more refuses.")` — a ceiling, not a behavior switch, consistent with the existing ceilings. Fifty bounds the worst case to fifty sequential accepts, each already budgeted (tokens, rows, time) by the single-accept path. Rejected: unbounded envelopes (no backpressure story) and parallel accepts (nondeterminism for zero operator benefit at this scale).

## Data Storage

Metadata chain, tenant RLS, no dual-schema readers. No migration: `intake_job` already carries nullable `duplicate_of_job_id`, per-tenant unique `submission_key`, and per-tenant unique `investigation_id`, which is exactly the shape B4 needs. Repositories gain `record_duplicate` (insert with disposition `duplicate`, reason naming the original job); `_to_domain` already maps the column. Frame rows are untouched by repeats — the shared frame is recorded once by the first item's accept.

## Data Structures

Input and output schemas stay separate, never shared. `IntakeRequest` and `IntakeJob` are unchanged: single `accept` neither sends nor receives anything new, and duplicate rows ride the existing job shape. `BatchIntakeRequest` and `BatchIntakeResult` are defined in B1 with frozen-model defaults; `jobs` is a plain tuple in input order so counts (`accepted`, `rejected`, `duplicate`) are derived by callers, never stored. `IntakeConfig` gains `max_batch_items` per B5. No frame-schema version change: batching adds no frame fields, so new frames still pin `v2` and recorded `v1` frames still replay untouched.

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `BatchIntakePort` | `accept_batch(request) -> BatchIntakeResult` | New; `IntakeService` satisfies it structurally |
| `IntakePort` | `accept(request) -> IntakeJob` | Unchanged shape, unchanged contract |
| `DbJobStore` | `record_duplicate(...) -> IntakeJob` | New; replay-check-then-insert, same as `create` |

Builders are unchanged: batching adds no dependencies, so `build_intake_accept_service` gains nothing — `accept_batch` is available on every built accept service. No routes, no CLI, no new outbound clients.

## Implementation Detail

Assembly order: model deltas (`BatchIntakeRequest`, `BatchIntakeResult`, `BatchIntakePort`) → pure `plan_batch` plus unit tests → `IntakeService.accept_batch` with the two passes → `record_duplicate` on the job store → scripted batch fake plus port contract → persistence and logging tests → docs tick.

```mermaid
graph TD
    E[Batch envelope] --> V[Pass 1 pure validate + plan]
    V -->|violation| R[IntakeValidationError, zero rows]
    V -->|plan| L[Pass 2 in-order loop]
    L -->|first seen| A[accept unchanged: replay, frame, intent, record]
    L -->|repeat| D[dup key check → recorded or new duplicate row]
    A --> O[Jobs slotted in input order]
    D --> O
```

`IntakeService.accept_batch` carries `@traced("intake.accept_batch")` plus `@timed("intake.accept_batch")` on the method, sharing one operation string so the span, metric, and log line join. One `logger.debug` at entry with tenant and item count; one `logger.info` landmark at exit with tenant, item count, and accepted/rejected/duplicate counts; `logger.warning` only on envelope refusals. The per-item loop logs nothing per iteration — counts ride the landmark — with `logger.trace` reserved for loop summaries if the loop ever grows a second concern. Every `except` carries the traceback per the house rule. No secrets, PII, payloads, or raw problem text — counts and identifiers only. `tests/foundation/test_port_logging.py` gains the batch boundary: one DEBUG plus one terminal INFO asserted, identifiers present, no payload text.

## Migrations

None. The `duplicate_of_job_id` column, both per-tenant unique constraints, and the RLS predicates already exist; the migration SQL pins in the persistence tests are unaffected. If a future batch need (batch rows, cross-item references) ever demands schema, it gets its own migration and its own design note — this design explicitly does not smuggle one in.

## Testing Philosophy

### Envelope validation with zero rows

Fail-closed cases raise before any store call: empty envelope tenant, empty item list, more items than `max_batch_items`, empty item problem, over-limit item problem, item tenant mismatch. Each test asserts the raise plus a zero row count on fake stores, proving pass one performs no I/O. The ceiling itself is parameterized, not environment-switched.

### Ordering and partial failure

A fixed three-item batch (accepted incident, intent-refused lookup, intra-batch repeat) returns jobs in input positions with dispositions `accepted`, `rejected`, `duplicate` respectively. The rejected item's reason matches the single-accept refusal text verbatim, proving the batch adds no refusal of its own. A second test shuffles the refusal position to prove verdicts track items, not slots.

### Replay stability

Resubmitting an identical envelope returns an equal result with zero new store rows: first-seen items hit the existing submission-key replay, repeats hit the deterministic dup-key replay. Mixed-version safety: an envelope repeating a `v1`-era frame replays the recorded `v1` job untouched. Recomposition (same items, different grouping) may record new duplicate rows under new dup keys — deterministic per envelope shape, documented in Risks, never silently merging.

### Tenant isolation

Item tenant mismatch refuses the envelope with zero rows. Cross-tenant identical problems never merge: fingerprints hash the tenant, so the same text under two tenants yields two frames, two jobs, and no duplicate linkage. The determinism proofs run the batch twice under tenant A and once under tenant B, asserting disjoint job sets.

### Contract and persistence

`assert_batch_intake_port_contract` in `tests/doubles/intake_ports.py` next to the existing intake contract: replay returns recorded, tenants stay apart, repeats return duplicate rows pointing at the first job. `ScriptedIntake` gains `accept_batch` with scripted duplicate semantics so consumers can test against the batch shape without a database. Repository round-trip proves duplicate rows persist `duplicate_of_job_id` and re-read equal. No live backends: every new test runs on scripted ports and SQLite, keeping the no-Docker slice green.

## Documentation Plan

### `docs/design/c08-batch-intake.md`

This document. The batch contract lives here; nothing about the envelope is specified anywhere else.

### `docs/design/c08-intake-and-triage.md`

Two forward pointers, no rewrites: the non-goals line naming batch intake as deferred points here, and the paragraph reserving `duplicate` plus `duplicate_of_job_id` for the batch envelope points here as the design that activates them. D1 stays verbatim — one problem per `accept` call remains true.

### `components/c08-intake/README.md`

The batch-deferred line points here and records the landed shape (separate port, two passes, sequential, no migration) in one paragraph. The vocabulary paragraph stays untouched.

### `docs/plans/recommendations.log`

The OPEN batch entry moves to PLANNED on design landing, then IMPLEMENTED with gate counts when the build lands. No other entries change.

### `docs/architecture/component-build-map.md` changes

None. The C08 row already lists batches and jobs, and this design adds no new component edges — batching is internal orchestration over the existing profile, grant, catalog, and dispatch seams. If a later need (C01-driven fan-out, batch status reads) adds an edge, that design updates the map.

## Risks / Trade-offs

### Duplicate keys depend on envelope shape

`frame_id:dup{n}` keys on occurrence position within the submitted envelope, so the same repeat submitted inside two different envelopes records two duplicate rows. Accepted: both rows are deterministic per envelope, both point at the same first job, and neither disturbs the accepted row or any replay. The alternative — position-independent duplicate identity — would need content-derived occurrence counting across history, which is a query, not a key.

### Sequential latency is the ceiling times single-accept cost

Fifty sequential accepts is the worst case, each carrying profile resolution, vocabulary snapshot assembly, and a best-effort submit. Accepted: the ceiling bounds it, per-item costs are already budgeted by the single path, and determinism (no constraint races, in-order submits) is worth more than fan-out at intake scale. If operator envelopes ever press the ceiling, the remedy is raising `max_batch_items` with measured latency — not concurrency, which would need a determinism argument of its own.

### Phantom investigation scopes on duplicate rows

Duplicate rows mint an `i-` scope that never runs. Accepted: the scope is inert by construction (no intent validated, no submit, no claims), and the reason names the original job, so operators auditing scopes see exactly one live scope per content. Any future consumer of jobs must filter on disposition `accepted` — the landmark log and the result shape both make the non-accepted set explicit.

### Profile re-resolution per item

Pass two resolves the tenant profile once per first-seen item through the unchanged `accept` path rather than hoisting it. Accepted: hoisting would change single-accept behavior (forbidden by B1's freeze) for a saving bounded by the envelope ceiling; repeats skip resolution entirely, which is where the real waste would have been.
