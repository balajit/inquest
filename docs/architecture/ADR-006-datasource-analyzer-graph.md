# ADR-006 — Datasource Analyzer Graph with Velocity and Freshness

Status: proposed. Date: 2026-11-08.

## Context

The catalog sweep reflects one namespace of tables for scoped investigation support, but drops everything outside the allowlist silently, knows nothing of activity over time, and ignores the two instruments heavy-write tables carry by construction: created-timestamp columns and partitioning schemes. Meanwhile the code graph already thinsk ranks structural hubs. The transactional core of a schema — the tables investigations should start from — sits at the intersection of structure and activity, and no component computes it.

## Decision

Extend the sweep into an analyzer graph: every visible owner swept with one recorded outcome per object; row-count velocity folded into per-table EWMA windows (hourly/daily/weekly/monthly, O(1) each); write freshness from event-time column probes and partition-slice counts; ranking fuses structure with capped additive activity terms, every firing signal a reason. Snapshot consumption is atomic (metadata plus counts together or nothing). Counts and outcomes stay out of the structure hash. Verify was hybrid (fast probe plus supervised background sweep) — superseded: verify now returns the flag only and the sweep is an explicit submit (see D13); counts ride an hourly poller with write-time rollup into one stats table plus folded snapshot windows. One migration (stats table), no new grants; a second monitor credential is shaped in the request but Phase-2-gated. Sweep status gains one poll endpoint plus a handle on verify and datasource reads.

## Alternatives Rejected

Raw sample history without retention or consumer — rejected, unbounded growth; the stats table ships with a 90d TTL, janitor delete, and the snapshot O(1) read path so raw rows serve audit only.
Naive window differencing — rejected, irregular sampling makes diffs garbage; rates plus EWMA are the sound primitive.
Multiplicative centrality-times-activity scoring — rejected, lets hot log tables dethrone structural hubs; capped additive promotes within reason.
Qualified-only scopes and grant checks — rejected, invalidates stored scopes and mass-refuses existing bare grants; bare compatibility with qualified matching underneath.
Deriving read/update hots from counts — rejected as unsound; reads and in-place updates leave no trace in levels, and the design states the real source per hot type.

## Consequences

`c06-runtime` owns the sweep, index, windows, probes, and poller; `c12-edge` owns the propose/verify/key-tables consumption plus sweep handles; `c05-code-intelligence` owns the fused ranking term. The structure hash is write-only audit history — it records which structure served a run and never admits or refuses an investigation; admission is live grants plus live membership on every pull (`revalidate` implements resolve-based admission, the diagnostics gate drops its hash half). Consumers obey the reorder-never-narrow law (routing: verified owns, hotness, freshness, grant-aware ordering; investigations: live join graph, partition-slice planning, velocity-as-evidence, surfaced refusals). Full detail lives in `docs/design/datasource-analyzer.md` under `REQ-db-003`. The open consumption question — what the agentic loop reads vs what deterministic ports enforce — is tracked in the ledger and must resolve before the ranking term ships, since it fixes the reason vocabulary the agent parses.
