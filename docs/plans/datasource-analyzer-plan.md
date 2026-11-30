# Plan: Datasource Analyzer Implementation

Status: phases 1–5 built and committed; what follows runs under explicit go per item, in the order recorded under Next sequencing.

## Source of truth

- Requirements: `docs/requirements/REQ-db-003.md` (draft).
- Contract: `docs/design/datasource-analyzer.md` (D1–D18).
- Decision record: `docs/architecture/ADR-006-datasource-analyzer-graph.md` (proposed).
- Phase-0 gate: `docs/plans/oracle-live-verification.md` — `/tmp`-only live proof precedes any Oracle behavior claim.

## Worklist

### Phase 1 — Sweep runner and handles

- Sweep run records, per-datasource single-flight, explicit sweep-submit (202 plus run key) plus `GET datasource` state plus `GET .../sweeps/{run_id}` status endpoint, UI poll rendering; verify returns the flag only.
- Rules pinned by tests: second trigger returns the same `run_id`; failed sweep leaves `verified` true; blocking reflection on bridge/pool, never the event loop.
- Gates: `ruff`, `mypy` strict on touched files, new c12 route tests green, existing suites green.

### Phase 2 — Analyzer shapes and index

- `TableSchema.schema_name`, `AnalyzedTable`, `SchemaNode`, `DatasourceCatalog`, pure `build_catalog_index` — fixture-only unit tests.
- Case-insensitive `(schema, name)` matching updates with pins; qualified-first grant precedence with attribution.
- Gates: fixture goldens, `PresetSnapshots` still parse.

### Phase 3 — Oracle sweep behind the Phase-0 gate

- Owners, views/mviews/synonyms, per-call PK/FK guards, `LONG` handling, synonym-as-node, cross-schema edge missing list, bounded counts, event-time probes, partition-slice counting.
- Phase-0 `/tmp`-only proof (synonym resolution, `MIN/MAX` probe, `ALL_TAB_PARTITIONS` read, bounded count) must pass first — no repo row runs against Oracle before it.
- Gates: c06 sweep tests, live-proof notes recorded, no live touches from units.

### Phase 4 — Stats table and poller

- Migration 0014 (investigations chain, after 0013): `datasource_table_stats` with RLS, indexes, 90d TTL plus janitor; folded windows live as nullable row columns on the snapshot (single schema, not the snapshot JSON — Phase 3 banked signals as columns, windows extend them).
- Metadata migration 0016: nullable `stats_polling_disabled` on `tenant_datasource` (NULL means enabled) for the per-datasource disable flag.
- Poller loop: 1h tick, auto-enroll on first sweep, disable flag, running-sweep skip, per-table timeout plus global budget, single-transaction dual-write (sample row plus folded windows), never flips `verified`.
- Gates: dual-write atomicity tests, skip-rule tests, janitor test, migration upgrade/downgrade test.

### Phase 5 — Capture and consumer integration

- Capture: graph build always, qualified matching, rewrite-vs-touch, D8 inline net retained.
- `revalidate` resolve-based admission; diagnostics gate drops hash half, logs drift.
- Propose display (qualified names; refusal aborts fail-closed naming the table for human escalation, no partial proposals), `_key_tables` snapshot branch, ranking velocity/freshness term with reasons.
- Routing: verified owns, hotness tiebreak, grant-aware ordering, activity-hint-hit benchmark counterpart.
- Gates: contract goldens (refused plus hotness reasons), timestamped-reason pins, hinted==unhinted suites still green, full `pytest` plus integration pass per the house rule.

### Phase 6 — Docs and ledger close

- Operator-management subsection (propose-refused surface, dual-credential roles), agentic-vs-deterministic discussion resolved before the ranking term ships, ledger items moved to `IMPLEMENTED` with gate evidence or explicitly carried.

## Next sequencing (agreed 2026-11-09, revised; explicit go per item)

- Complete (gates green, uncommitted): live-signal seam plus shared hot-list tools plus convergence — operator-side publishing (poller stamp per tick, verify write-through in the flag-flip handler, tick reconciliation of unenrolled rows), agent-side port over runtime-owned data, thin loop wiring with fail-open degrade, tenant-scoped narrow-by-default tools, migration of the overlapping operator readers onto the shared tools with no grandfathering, and the legacy tool upgrade to explicit truncated/total payloads.
- Next: datasource lifecycle integrity — delete cascade first (definition delete drops snapshot plus signals plus stats rows; no behavior change to live flows), then auth-death flips verified on the closed auth-failure set with signals write-through in the same handler; timeouts, network faults, and budget exhaustion never flip. Gate: timeout-does-not-flip proof, loud-log paths, full unit gate.
- Then: UI flow enablement — operator reads go through the shared tools (signals, activity, rank reasons; no bespoke UI endpoints); admin-only single-datasource sample-now reusing poller budgets outright (product, not scaffolding); auth-death refusal surfacing (credential-dead vs never-verified). No workspace overhaul. Gate: manual end-to-end Oracle flow onboarding → verify → sample → rank → consult.
- Then: Postgres counts/probes/poller enrollment (bounded counts, optional system-catalog sizing; event-time probe reuse verified at build time) — only after the Oracle flow passes. Not general Postgres parity.
- With the count-path work: partition-aware diagnostic planning as the optimization item — design note first (recency predicate on the event-time column first, partition-slice SQL second), then planner shape, template-hash versioning, direct dependency validation, and separate evidence knobs. Oracle-first; trigger is diagnostic timeouts on partitioned heaps if they bite earlier.
- Later: dual-credential sweep plus dictionary depth as investigation-loop depth — only when traces show update/read-hot would have changed consult order (evidence-driven, not speculative).
- Parallel path: integration baseline against live backends — starts after Oracle-side testing completes; fixes the 503-vs-502 mapping, hardens absent-backend skips, and documents the two unlisted modules in the suite README. Non-gating for the seam and partition work.
- Deferred: RLS on/off switch — fully specified (flag, `session_for_tenant()` choke point, dual-mismatch startup gate, posture surfacing) and parked as the first act of prod-readiness preparation per owner direction 2026-11-09.

## Explicitly out of this plan

- RLS enforcement in any form — deferred to prod readiness (see Next sequencing).
- Temporal migration of the poller (named split trigger, not work).
- Phase-2 dictionary depth (`DBA_TAB_MODIFICATIONS`, segment stats) — shaped, gated, unbuilt.
- Automatic scheduling beyond the 1h poller tick; refresh cadence stays caller-driven via `counts_max_age`.
- Any production Oracle run before the designated investigation login exists (still gated on the credential, which gates only the live proof — never the design).
