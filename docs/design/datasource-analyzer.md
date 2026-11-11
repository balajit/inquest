# Design: Datasource Analyzer Graph

Change name: datasource-analyzer. Scope: extend the runtime catalog sweep (`c06-runtime`) with a per-object outcome graph, velocity/freshness tracking, and partition-aware counting; feed the result into propose/verify/key-tables (`c12-edge`) and ranking (`c05-code-intelligence`). Hybrid verify with sweep handles, one hourly poller, one stats-table migration, no new grants required.

## Context

`DatabaseCatalogService.capture()` reflects one namespace of tables plus columns, keys, and foreign keys, gated per table by `GrantPort`, hashed for structure-drift detection, and consumed by propose (visible-table list), verify (allowlist re-check), and key-tables (code-derived ranking that already accepts `row_counts` but is never given them). The code graph in `code_intel` already establishes the patterns to reuse: closed edge vocabulary, adjacency plus missing-target lists, and hub scoring with reasons. What is missing: full-estate coverage (all owners, views, synonyms), per-object outcomes instead of silent drops, any notion of activity over time, and any use of timestamp columns or partitioning that heavy-write tables carry by construction.

## References

- `src/inquest/runtime/db.py` — `capture()`, snapshot persistence, error taxonomy; Oracle specifics live in `src/inquest/runtime/oracle/` (`reflect.reflect_oracle_sync` is the extension seam). New code never imports the dialect child from consumers: `DatabaseCatalogPort`, `run_select_one`, and `DatabaseDialect` are the whole seam.
- `src/inquest/code_intel/graph.py` — port/request/result skeleton, closed edge vocabulary, missing-targets-stay-missing doctrine; the pattern source.
- `src/inquest/code_intel/traversal.py` — forward/reverse adjacency plus missing list; the index pattern.
- `src/inquest/code_intel/tables.py` — `rank_key_tables` formula and reason vocabulary; the consumer contract.
- `src/inquest/operator/org_capture.py` — `OutcomeKind`, per-item outcomes, `bucket_for`, guarded sweep; the failure-handling pattern.
- `docs/design/db-live-investigation.md` — scoped binding, grant gating, fingerprint revalidation; the constraints this design obeys.
- `docs/plans/oracle-live-verification.md` — Phase-0 `/tmp`-only live proof gate that precedes any Oracle behavior claim.

## Goals / Non-Goals

Goals:

- One sweep reads every visible owner: tables, views, materialized views, synonyms, columns, keys, foreign keys, with one recorded outcome per object.
- Write-hot and churn derive from count rates over folded windows; freshness derives from event-time columns; partitioned tables count recent slices, not full scans.
- The snapshot is atomic: metadata and counts together or nothing; key-tables without a snapshot behaves byte-identical to today.
- Counts and outcomes stay out of the structure hash; banked templates never invalidate on refresh, and hash mismatch alone never refuses a pull.
- Ranking fuses structure (fan-in, owns) with activity (velocity, freshness) and states every firing signal as a reason.
- Routing consumes verified owns, per-schema hot lists, freshness, and grant-aware ordering through the existing ranker and tool seams.
- Investigations consume the live join graph, partition-slice planning, velocity-as-evidence, and surfaced refusals; every activity claim carries its as-of timestamp.
- Verify stays a fast probe and returns only the flag; the sweep is an explicit submit that returns its run key at once for polling; a failed sweep never un-verifies a proven connection.
- A scheduled poller captures hourly count samples into a stats table and folds them into the snapshot windows in the same transaction; auto-enrolled on first successful sweep, one datasource at a time.

Non-Goals:

- No new REST route; `capture()` builds the graph for whatever it reflects and inheritors (propose, verify, key-tables) consume it.
- Counts, outcomes, and folded windows persist as nullable row columns on the snapshot (migrations 0013, 0014); raw samples live in one stats table with one migration (see §Data Storage).
- No read-hot or update-hot claims from counts; the observability matrix (§Decisions D6) states the source per hot type.
- Raw samples serve audit and ad-hoc windows under a 90d TTL with janitor delete; readers use the O(1) folded snapshot path and never scan them.
- No automatic scheduling; refresh cadence is caller-driven via staleness (`counts_max_age`).
- Activity signals never narrow scope: they reorder consult order and truncation survival only, never exclude a table from a pull (the routing R3/R4 law).

## Decisions

### D1 — Snapshot-atomic consumption

The unit `_key_tables` consumes is the whole snapshot. Snapshot present: merged ranking over snapshot tables plus counts, live-only tables included with an explicit reason. Snapshot absent: today's code-only path, unchanged. Rejected: separate toggles for counts vs metadata — rejected, no such state exists; the sweep writes one artifact.

### D2 — Schema-qualified identity with bare compatibility

`TableRef` carries optional `schema_name` while keeping `table_name` bare. Reflection preserves the owner/schema on every live table and includes it in the structure fingerprint; static DDL parsing preserves it too, with same-name definitions in different schemas kept as distinct entries. Qualified matching has landed for parse, link, rank, index, grants, and capture scopes: qualified refs pin (schema, name) with fallback to an unambiguous bare resolution, and bare refs resolve only when unambiguous. Bare allowlist entries intentionally select every same-name schema (legacy scope semantics, grant-gated per table); the runtime diagnostic planner matches qualified-first with the same shared matcher, qualified refs pinning and bare refs resolving only when unambiguous. Rejected: qualified-only scopes — rejected, invalidates every stored scope; and bare-only identity — rejected, collides on same-name tables across owners.

### D3 — Grant check precedence, attributed

Per-object check goes out qualified-first, bare-fallback, case-insensitively; the capture result records the admitting form per table (`grant_forms`) and refusals carry every form tried (`forms`), while the reason keeps the closed grant vocabulary. Rejected: qualified-only checks — rejected, every existing bare grant would mass-refuse on day one.

### D4 — Guarded sweep with abort-on-auth-death

Every per-object step runs through a guarded wrapper modeled on org capture's `_guarded`; failures map onto the closed per-object outcome vocabulary (`ok`, `guarded`, `timeout`, `skipped`). Authorization death aborts the whole run (fail fast); all other failures record and continue. Tables and materialized views fetch PK/FK per call with guards; views skip key fetches entirely (no key metadata to fetch, attempting the calls would only record expected driver variance as degradation). Synonyms are emitted as nodes carrying `refers_to` (`schema.name` for local bases, `None` for remote db-link bases); unresolved or remote bases resolve to `guarded`. `LONG` coerces to `TEXT` and `LONG RAW` to `BLOB` at column mapping time. Partition dictionary reads try the full row (`HIGH_VALUE` included) first and fall back to the slim row when the driver refuses the `LONG` column. Rejected: abort-on-first-failure — rejected, one revoked table must not blind the estate.

### D5 — Rates over folded windows, not diffs

Sampling is irregular (budget skips, timeouts), so velocity is a rate `(c1-c0)/(t1-t0)` smoothed per window by EWMA (`v ← α·rate + (1-α)·v`, large α for hourly, small for monthly). Per table stored: `last_count`, `last_ts`, `v_1h`, `v_24h`, `v_7d`, `v_30d` — O(1), no raw history. Fewer than two samples: velocity unknown, rank by level (today's behavior). Samples come from bounded exact `COUNT(*)` reads (partitioned tables sum the newest slices per D7, otherwise one full-table count) plus a bounded `MAX(event-time)` probe per D7; each read carries the per-table timeout and shares the global count budget, and budget exhaustion or a per-read timeout records `timeout` without raising. Rejected: raw sample retention — rejected, unbounded growth for no consumer; and naive window differencing — rejected, garbage under irregular sampling.

### D6 — Observability matrix (what each hot may claim)

Counts observe levels, hence growth (write-hot) and shrinkage (churn) only. Update-hot comes from code-mined `UPDATE` frequency today and `DBA_TAB_MODIFICATIONS` in Phase 2; read-hot comes from code-mined `SELECT` frequency today and segment statistics in Phase 2. Negative count cliffs that remain nonzero record `reload-suspected` and contribute zero hotness; a drop to exactly zero resets velocities and reports a distinct `zeroed` signal instead — counts alone cannot distinguish a purge from a reload, so zero never accuses. Mild steady shrinkage records `churn`. Views and synonyms never carry counts or probes (outcome `skipped`); tables and materialized views without a count request stay structure-only with no outcome downgrade. Per-object `guarded` means a dictionary or reflection call degraded; `timeout` means the per-table timeout or the global count budget fired. Rejected: deriving read/update hots from counts — rejected, reads and in-place updates leave no trace in levels; any such claim is unsound.

### D7 — Event-time columns and partition awareness

Column reflection classifies event-time candidates (temporal type × name pattern) with zero extra queries. Refresh prefers a bounded `MIN/MAX` probe on the top candidate (often index-only) over `COUNT(*)`; `MAX` alone answers alive-now from a single sample. Partitioned tables expose scheme plus per-partition dictionary rows; range-partitioned tables refresh velocity by counting recent partitions only. Tables with neither signal record `no-event-time-signal` and use count velocity. Rejected: full-table counts where a probe or slice suffices — rejected, minutes vs milliseconds on write-hot heaps.

### D8 — Count refresh is a separate cheap cadence

Request carries `counts_max_age` (default 24h, tunable per component config). A snapshot read with stale counts refreshes counts inline, bounded by the global count budget; tables (never views) each carry a per-table timeout, and over-budget tables record `timeout`. Count refresh never changes table membership and never touches structure, the structure hash, or `reflected_at`; it sets `counts_at` and rewrites (never touch-updates) the row. Rejected: always-fresh-on-read — rejected, unbounded cost on huge estates; and a separate refresh route — rejected, staleness-triggered inline keeps every consumer fresh without new surface.

### D9 — Ranking fusion is additive and capped

Velocity/freshness enter `rank_key_tables` as an optional, capped additive term with reason strings (`write:+1.2k/d`, `written:5m-ago`, `reload-suspected`, `churn`, `zeroed`). Growth normalizes against the estate maximum (`2.0 × rate/max`, capped at the owns-seed magnitude) and freshness adds at most 0.5 for writes within 24h, so hotness promotes without dethroning structural hubs. Rejected: multiplicative fusion — rejected, lets a hot log table outrank the transactional core; and silent score changes — rejected, every firing signal is a reason.

### D10 — Dual-credential sweep is Phase 2, shaped now

The sweep request shape reserves two role-tagged credential refs (app for structure/counts/probes, monitor for dictionary depth). Phase 1 ships app-only; dictionary depth (`DBA_TAB_MODIFICATIONS`, segment stats) attempts only when the monitor credential is bound and skips silently otherwise. Outcomes attribute the credential role per object. Rejected: requiring both credentials — rejected, the core must work on a single app login.

### D11 — The structure hash never admits or refuses an investigation

Admission is evaluated against live grants and live table membership on every pull. The structure hash is write-only audit: recorded on every banked template and every execution as which-structure-served-this-run. Concretely: `revalidate` implements its own documented contract — same hash runs; different hash resolves every referenced table against the live index, runs plus rewrites the stored hash when all resolve, and refuses naming the missing tables only when some do not. The diagnostics inline gate drops its hash half: unresolvable tables are already excluded by the live allowlist filter, an empty plan set stays the existing miss-with-reason path, and a hash change becomes a logged drift observation, never a refusal. Rejected: hash-equality admission — rejected, it refuses pulls the live checks would admit and answers a version question no single-live-database system should ask.

### D12 — Activity reorders; it never narrows

Every consumer of velocity, freshness, and hot lists obeys the routing R3/R4 law: signals change consult order and truncation survival, never the consulted set. A cold table is consulted later, never excluded; a refused table is ordered around, never scope-narrowed on (narrowing stays with grants and allowlists). Scope-hint reasons carry activity (`hot:+1.2k/d top-writer:FIN`) so the step-zero pull inherits the ordering. Rejected: activity-gated scope — rejected, it trades the hinted==unhinted guarantee for unmeasurable exclusions and collapses the benchmark story.

### D13 — Split verify and sweep: fast probe, explicit submit, polled handle

`verify_tenant_datasource` keeps its throwaway-probe shape and returns `verified=true` only. The sweep is an explicit submit: `POST .../datasources/{id}/sweep` requires a verified datasource, returns the run key at once with 202, and the UI polls `GET .../sweeps/{run_id}`. The sweep runs supervised in the background (run record, per-datasource single-flight — a resubmit while one runs returns the existing `run_id` — blocking reflection on the shared bridge/pool, never the event loop). `GET datasource` exposes `sweep_state` so the UI renders it on every visit; a new `GET .../sweeps/{run_id}` mirrors the org-capture status endpoint for polling. Completion merges the read into the stored snapshot — current tables win, preserved rows keep last-good knowledge, live refusals drop — because no run is authoritative over another. There is no table ceiling to cut the result. Configuration changes supersede and cancel the old run, and terminal handles are pruned opportunistically. Failure marks the run `failed` with a closed public reason and leaves `verified` untouched: the probe proved the connection, the sweep is enrichment, and a failed sweep must never un-verify. Rejected: eager inline sweep — rejected, full-estate reflection inside verify makes the endpoint feel broken on large estates; verify-enqueued background sweep — rejected, coupling the probe to the sweep hides the submit behind a connection check and leaves the UI polling a handle it never asked for; and silent background work with no handle — rejected, the admin must see "sweep in progress" without a second call.

### D14 — Count poller with write-time rollup and a stats table

A scheduled in-process loop (serve lifespan; single-fleet holds per the scaling rule, Temporal scheduled workflow named as the second-writer split-trigger migration) ticks every 1h. Each tick enrolls verified-plus-swept datasources (auto-enrolled on first successful sweep, per-datasource disable flag), skips running sweeps, and per table takes a guarded count/probe/slice read within the per-table timeout and global budget. Each sample dual-writes in one transaction: a raw row in the new stats table plus folded windows (`last_count`, `last_ts`, `v_1h/24h/7d/30d`, `counts_at`) in the snapshot. Readers use the O(1) snapshot path; raw samples serve audit and ad-hoc windows under a 90d TTL with janitor delete. The D8 staleness-triggered inline refresh stays as the net for unenrolled datasources and poller outages. The poller never flips `verified`; dead credentials surface as run/status failure, loudly logged. Rejected: read-time aggregation over samples — rejected, every ranking read would scan history; and a separate rollup job — rejected, write-time folding removes the second scheduler and the sample/aggregate lag entirely.

### D15 — Agentic investigation over deterministic evidence coverage

The agentic loop investigates; the deterministic portion measures how much of the agent's hypotheses have evidence. The loop stays advisory: it reads per-schema hot lists, freshness/activity reasons, and missing-reference facts to choose what to inspect and explain why — prioritization and investigation-context signals for forming and pursuing hypotheses. Grants, allowlists, and live table membership are deterministic safeguards enforced per operation by the retrieval ports, never by the agent. The deterministic portion reports coverage in a closed vocabulary — supported, contradicted, or missing — and does not choose the investigation or rank hypotheses. Investigative judgment stays with the agent; the closed vocabulary covers evidence coverage and retrieval outcomes only.

The trend inputs follow the same split: velocity windows, hot lists, and reasons are facts the agent may use; outcome labels are deterministic judgments with fixed rules. A drop to zero rows is never reload-suspected on counts alone — counts cannot distinguish a purge from a reload — so the fold resets velocities (no positive hotness credit) and reports a distinct zero-count signal instead. Reload-suspected is reserved for qualifying sharp drops that remain nonzero, or drops with independent corroboration. Rejected: agent-enforced grants — rejected, the agent advises, the ports enforce; and count-only reload verdicts on emptied tables — rejected, unsound without corroboration.

### D16 — One shared knowledge toolset for onboarding and investigation

The operator path and the investigation loop call the same tenant-scoped tools over the same knowledge base, so both sides see the same state by construction. The roles differ, not the visibility: the operator side onboards and seeds (capture, verify, poller stamps, reconciliation) while the loop consumes and prepares on demand (pure derivation over shared reads, shaped for the turn). Tools are caller-agnostic — tenant id plus query args in, bounded reads out — and narrow by default: tools over inherently narrow reads require scoping arguments (repo, datasource, table refs), while broad enumeration tools (repos.list, tables.hubs, datasources.hot, edges.unresolved, unfiltered services.list) are hard-capped with explicit truncated/total flags instead of scope gates. Either way every loop-reachable tool is bounded, so a turn can peer at what it needs but never boil the ocean. Existing per-plane readers that duplicate tool logic migrate onto the shared tools at build time — no grandfathering while in dev phase. Rejected: bespoke readers per plane — rejected, two implementations of one concept drift until the operator display and the agent reasons disagree; and unbounded loop-reachable reads — rejected, unbounded work must never be one tool call away from a turn.

### D17 — Live signals publish write-side, never served operator-to-loop

The loop reads datasource liveness from a signals read-model in the investigations chain, never from operator services at turn time: dependency flows from management writes to investigation reads, not the reverse. The poller stamps enrolled targets each tick and reconciles rows for no-longer-enrolled targets (deleted, disabled, unverified) so the model cannot serve ghosts. The verify path upserts the signals row immediately after the flag flip in the same route handler — the definition row stays the source of truth while the read-model write rides a second chain, so single-transaction atomicity is unavailable by construction; ordering (flag first, signals second) plus a loud log plus next-tick healing bounds the partial-failure window to one tick. A human-visible verify is therefore effective immediately instead of lagging a tick; hotness needs no such write-through because folded windows are inherently trailing and hourly lag is semantically correct. The loop fetches best-effort and degrades to unsigned signals on any miss, preserving the hinted==unhinted guarantee. Rejected: agent-to-operator service calls on the hot path — rejected, couples investigation availability to the management plane; and tick-only stamping — rejected, leaves a fresh verify misread for up to an hour.

### D18 — Verified means provably live: auth-death un-verifies, deletes cascade

The verified flag is a liveness claim, not a historical record. Runtime flips come only from the closed auth-failure set mapped to AuthFailedError (Oracle 1017/1005, Postgres SQLSTATE 28*, permission errors — the shared map_db_error taxonomy; the sweep guard uses its Oracle-code subset for abort-on-auth-death), with the signals write-through in the same handler so the loop sees unverified immediately. Lifecycle transitions also clear it (definitions start unverified; any definition edit un-verifies pending re-probe). Timeouts, network faults, and budget exhaustion never flip: a transient blip must not un-verify a datasource, and the gate test proves a timeout does not flip. Deleting a datasource definition drops its snapshot plus signals plus stats rows in the same handler (best-effort, loud log), so no read-model serves a deleted datasource; the poller reconcile and the stats TTL stay as backstops, not the mechanism. Rejected: flip-on-any-failure — rejected, turns transient noise into consult-order churn; and definition-only delete — rejected, leaves ghost rows that outlive the tenant's intent.

## Data Storage

Two homes. Graph, outcomes, windows, and freshness live as nullable row columns on the snapshot (single schema: Phase 3 banked signals as columns, Phase 4 extends them); raw count samples live in a new stats table:

```text
snapshot: {
  ...existing StoredCatalog fields...,
  schemas: [{owner, tables[], views[], synonyms[], hot_tables{1h,24h,7d,30d}}],
  outcomes: [{schema, name, outcome, reason, credential_role}],
  trend_outcomes: [{schema, name, trend}] per table folded by the count fold,
  counts: {last_count, last_ts, v_1h, v_24h, v_7d, v_30d, counts_at} per table,
  freshness: {event_time_columns[], last_write_ts, age_span} per table,
  partitions: {scheme, key, count, latest{name, rows}} per table,
  missing: [{kind, ref, reason}]
}
```

The structure hash (stored in the `fingerprint` field, name retained for schema stability) covers structure fields only (tables, columns, keys, FKs) — counts, outcomes, windows, freshness, and missing lists are explicitly excluded. It is a drift-detection hash over the single live state, not a version identifier: there is exactly one live database, no version history is retained, and every refresh overwrites in place. `reflected_at` marks the last structural sweep; `counts_at` marks the last count refresh; `checked_at` keeps its verification meaning.

Raw samples live in a new `datasource_table_stats` table (investigations chain, migration 0014):

```text
datasource_table_stats:
  id UUID PK, tenant_id String(128) indexed, datasource_id String(128),
  schema_name String(128), table_name String(128), taken_at DateTime(tz),
  row_count BigInteger, source String(16), duration_ms BigInteger nullable,
  created_at / updated_at (house timestamps)
  unique (tenant_id, datasource_id, schema, table, taken_at),
  index (tenant_id, datasource_id, schema, table, taken_at desc),
  tenant RLS predicate (same shape as sibling tables),
  retention: janitor deletes rows older than 90d (configurable).
```

One row per table per poll tick. The poller writes the sample row and folds the snapshot windows in the same transaction; readers use the snapshot O(1) path and never scan this table.

## Data Structures

Input (extends `DatabaseCatalogRequest`, all new fields optional with defaults):

```text
AnalyzeRequest {
  tenant_id, source(DatasourceRef), table_allowlist?,
  force_refresh: bool,
  counts_max_age: str = "24h",
  app_credential_ref: str, monitor_credential_ref?: str
}
```

Output (extends `DatabaseCatalogResult`, additive only):

```text
AnalyzeResult {
  tables: (TableSchema+schema, ...), dialect, reflected_at, counts_at,
  from_snapshot: bool, truncated: bool, limitation_code: str,
  outcomes: (TableOutcome, ...),   # one per swept object
  refused: (RefusedTable, ...),    # operator-facing subset with reasons
  missing: (MissingRef, ...),      # unresolved FK targets, dangling synonyms
  hot_tables: {schema: {window: [names]}},
}
```

`TableOutcome {schema, name, kind, outcome, reason, credential_role}` with outcome in a closed vocabulary (`captured`, `refused`, `timeout`, `not_found`, `missing_base`, `reload-suspected`, `churn`). Request and result stay separate models; no shared envelope.

Sweep run (background handle, mirrors org-capture run records):

```text
SweepRun {run_id, tenant_id, datasource_id, state, detail,
  owners_done, owners_total, tables_swept, tables_refused,
  started_at, updated_at}
SweepState on datasource read {state: idle|running|done|failed,
  run_id?, progress{done, total}?, updated_at?}
```

`VerifyTenantDatasourceBody` response gains the sweep handle; `GET datasource` exposes `SweepState`; new `GET .../datasources/sweeps/{run_id}` returns the run for polling. Single-flight per datasource: a trigger while one runs returns the existing `run_id`.

```mermaid
graph TD
    verify[Verify probe PASS] --> run[Sweep run enqueued]
    run --> sweep[Full sweep background]
    sweep --> snap[StoredCatalog JSON]
    poll[Count poller 1h] --> stats[(stats table raw samples)]
    poll --> snap
    snap --> cap[capture result]
    cap --> propose[propose: qualified visible list; refusal aborts fail-closed]
    cap --> verify2[verify: allowlist re-check]
    snap --> keytables[key-tables: merged ranking]
    codemeta[code DDL + operations] --> keytables
    owns[profile owns] --> keytables
```

## Interfaces

New REST surfaces (sweep handles); changed surfaces otherwise:

| Surface | Change | Errors |
|---|---|---|
| `POST .../datasources/verify` | returns `verified` only; no sweep | unchanged codes; probe failure still refuses with no sweep |
| `POST .../datasources/{id}/sweep` | 202 plus the run key at once; resubmit while running returns the existing key | 400 datasource not verified; 404 unknown datasource; 409 capture busy |
| `GET .../datasources/{id}` | exposes `SweepState` | unchanged codes |
| `GET .../datasources/sweeps/{run_id}` | run status for polling (tenant-scoped, mirrors org-capture status) | 404 on foreign/unknown run |

| Surface | Change | Errors |
|---|---|---|
| `POST .../datasources/propose` | tables are schema-qualified display names; a grant refusal aborts fail-closed with a 403 naming the qualified table, reason, and tried forms for human escalation (scope narrowing or grant review) — never a silent partial proposal | 403 on refusal, unchanged otherwise |
| `capture()` port | `counts_max_age` param; inline count refresh on staleness; graph build always | `DatasourceRefusedError` aborts fail-closed, naming the qualified table |
| `_key_tables` helper | one snapshot branch: snapshot present → merged ranking; absent → today's path | unchanged codes |
| `rank_key_tables` | optional velocity/freshness input, capped additive term, new reasons | pure function, no errors |
| UI propose modal | renders the qualified visible list; a refusal surfaces the named table for human follow-up | actionable per-table reasons |
| Routing ranker + tools | verified-owns grounding, hotness/freshness signals, grant-aware ordering; per-schema hot-list tool reads deferred (reasons carry activity into the step-zero pull today) | empty signals route blind (today's behavior) |
| `ScopeHint` reasons | carry activity (`hot:+1.2k/d top-writer:FIN`) into the step-zero pull for consult order | hints order only, never narrow |
| `plan_queries` | qualified matching for touchpoints, FK walks, and the inline gate (partition-aware pruning deferred: plans fall back to full-table scans on partitioned heaps) | falls back to full-table planning without a scheme |

## Implementation Detail

Assembly order: (1) sweep runner — run records, single-flight, verify-handle plus status endpoints, UI poll; (2) shapes plus pure `build_catalog_index` over fixtures; (3) Oracle sweep extension behind the Phase-0 live-proof gate; (4) stats-table migration plus poller loop with dual-write; (5) capture integration (matching, precedence, rewrite rules, D8 net); (6) consumer updates (qualified propose display with fail-closed named refusal, `_key_tables` branch, ranking term); (7) docs and ledger close. Settings: `counts_max_age` (default 24h), poll tick (default 1h), per-table count timeout, global count budget, EWMA alphas, stats retention (default 90d) — all per-component `from_env()` on `INQUEST_*`, version-pinned behavior never env-switched. Background work: sweep runner plus poller loop in the serve lifespan (bridge/pool for blocking reflection, idempotency keys on triggers); Temporal scheduled workflow named as the second-writer split-trigger migration, not built now.

## Migrations

One: `datasource_table_stats` (shape in §Data Storage) on the investigations chain as 0014, with tenant RLS predicate matching sibling tables. Column names spell out `schema_name`/`table_name` (`table` is reserved in PostgreSQL). No dual-schema readers: the stats table is new surface, not a rewritten one.

## Testing Philosophy

Core: fixture-only unit tests for index building, EWMA folding, precedence matching, structure-hash exclusion, and rewrite-vs-touch rules. Contract: golden proposal outputs with qualified display names and hotness reasons asserted; refusal path asserts the named qualified table; `revalidate` pins resolve-based admission (changed hash with all tables resolving runs and rewrites; unresolvable tables refuse by name; hash mismatch alone never refuses). Replay: scripted catalog doubles extended with graph/outcome/velocity shapes; existing `PresetSnapshots` parse unchanged. Edge: route tests for qualified display names, bare-scope compatibility, grant-form attribution, sweep-handle round trip (verify returns handle, second trigger returns same `run_id`, failed sweep leaves `verified` true), and per-datasource single-flight. Poller: dual-write atomicity (sample row plus folded windows in one transaction), unenrolled/disabled/running-sweep skips, janitor retention. Measurement: the routing benchmark gains an activity-hint-hit counterpart (evidence hits inside the activity-hinted set), same harness as hint-hit rate; timestamped reason shapes are golden-pinned. Durable: no Temporal surface changes. Live Oracle stays in `/tmp`-only proofs per the verification plan; units never touch a live database.

## Documentation Plan

`docs/requirements/REQ-db-003.md` states the behavior (audience: owner, acceptance). This doc is the implementer contract. `docs/architecture/ADR-006` records the graph-plus-velocity decision and its rejected alternatives (audience: future architects). The operator-management design gains a subsection on refusal escalation (named qualified table plus reason on 403, human scope-narrowing or grant review) and dual-credential roles (audience: operators). The ledger tracks the dual-credential thought as an `OPEN` item; the agentic-vs-deterministic discussion is decided in D15.

## Risks / Trade-offs

### Activity excluded from the structure hash

**Risk:** Two snapshots with identical structure hashes can carry different counts, so hash comparison alone misses activity. **Mitigation:** `counts_at` plus per-table velocities are first-class fields; consumers compare activity signals, never the structure hash, for hotness.

### Stale activity misread as current

**Risk:** The agent reasons over a velocity or freshness value older than its window as if it were live, concluding a flow is hot (or dead) on expired evidence — the one new hallucination mode this artifact introduces. **Mitigation:** every activity claim carries its as-of timestamp (`counts_at`, window labels in reasons); the turn loop treats activity older than `counts_max_age` as flagged context, never load-bearing; goldens pin timestamped reason shapes so regressions fail loudly.

### EWMA tuning without estate data

**Risk:** Alpha and cap choices are guesses until real estates exercise them. **Mitigation:** Defaults are conservative (owns-seed magnitude cap), all values are config, and reasons expose firing signals so mistuning is visible before it is harmful.

### Oracle LONG handling for partition high values

**Risk:** `ALL_TAB_PARTITIONS.HIGH_VALUE` is a `LONG`; naive selection fails. **Mitigation:** Specified as a known implementation detail in the sweep phase with a fixture-free unit test against the handling, verified in Phase-0 live proof.

### Stale dictionary rows mislead hotness

**Risk:** `NUM_ROWS`/`LAST_ANALYZED` can be arbitrarily old. **Mitigation:** Staleness is recorded alongside every dictionary-sourced number and surfaced in reasons; dictionary rows order candidates, live probes confirm them.

### Poller becomes a second writer

**Risk:** The poller plus inline refresh plus sweeps all write the snapshot row; two fleet instances would double-poll and interleave writes. **Mitigation:** Single-fleet holds per the scaling rule; single-flight per datasource plus same-transaction dual-write keeps one instance safe. The second writer (or second fleet instance) is the documented split trigger for migrating the poller to a Temporal scheduled workflow or claim-row — named in D14, not built.

### Poller load on huge estates

**Risk:** An hourly tick over thousands of tables with per-table timeouts can overrun the tick and stack up. **Mitigation:** Global count budget caps each tick; over-budget tables record `timeout` and wait for the next tick; per-table slice/probe preference (D7) keeps the common case cheap; tick overrun logs loudly and skips (never overlaps) the next tick.

## Accessibility

Propose-modal refused lists render as text with named reasons (no color-only status), keyboard-reachable rows, and actionable per-table detail. Scope inputs keep bare-name typing with qualified match feedback.
