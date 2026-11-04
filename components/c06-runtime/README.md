# C06 — Runtime State

Kind-C adapters only, plus one owned snapshot table. Log search and database
catalog capture over tenant systems; no boundary cache (refused: tenant
writes outside platform visibility, no trigger).

## Boundary contract

- **Owns:** normalized log queries, safe search bodies (`match` only, never
  query strings), tenant-scoped indices plus `tenant_id` filters, page
  ceilings (`max_limit`, `max_window` with `truncated` + `limitation_code`),
  typed errors (auth blocks, rate-limited retries, missing index yields
  empty), ledger accounting via `@budgeted`; live catalog reflection
  (Postgres async, Oracle on the blocking bridge) into shared `TableSchema`
  rows, grant-gated per table with fail-closed refusal, fingerprint-gated
  snapshot persistence with rebuild-on-mismatch (scoped allowlist captures
  reflect allowlisted tables only and never touch the snapshot store, so a
  subset never overwrites the full-catalog row); connectivity probes
  (`SELECT 1` for Postgres/Oracle, info ping for search) typed to
  `ProbeStatus` with latency, implemented as `ProbePort` runners.
- **Does-not-own:** evidence banking and qualification (C04), grants (C11),
  orchestration (C01), persistence of any kind beyond the one snapshot table.
- **Ships-as:** adapters. Singleton search clients through the pool; pure
  builders carry no SDK imports. The snapshot table
  (`datasource_catalog_snapshot`, investigations chain, tenant RLS) is the
  single recorded exception to the no-owned-persistence row for this
  component: a content fingerprint is the concrete invalidation trigger the
  caching contract demands, so this is a triggered snapshot, not an
  untriggered cache.
- **Interfaces:** `interface.py` gains one port per build step
  (`LogSearchPort` first, `DatabaseCatalogPort` second). Requests and results
  are never shared across ports.

## Physical mapping

Production code lives under `src/inquest/runtime/` (owned by this component
per the manifest's `core_package`). Pure builders live in `logs.py`; the
search adapter lives in `elastic.py`; the client pool lives in `pool.py`.
This directory holds the contract surface: `README.md`, `manifest.py`,
`interface.py`, `config.py`, and `tests/`.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests layout (landed)
log search: normalized query, safe body, tenant scoping, ceilings (landed)
elastic adapter: scoped indices, typed errors, missing-index empty (landed)
fakes + contract tests per port (landed)
live-gated test via INQUEST_TEST_ELASTIC_DSN (landed)
database catalog: reflected catalog into shared TableSchema rows, grant-gated
  per table, fingerprint-gated snapshot on the investigations chain (landed)
connectivity probes: SELECT 1 and info ping typed to ProbeStatus with latency,
  runners implementing ProbePort via profile plus secret resolution (landed)
diagnostic queries: planner renders SQLAlchemy Core from allowlisted catalog
  objects (PK lookup, single FK walk, recency, existence), guardrails admit
  SELECT/WITH single statements over catalog tables only with per-table
  grants; verbatim SQL executes byte-for-byte through MCP servers
  (Crystal stdio plus SSE, ORDS endpoint, SQLcl sidecar) with retry on
  timeout/rate_limited/unavailable and fail-fast auth/ungranted; ?-only
  templates bank per tenant with a hard cap (landed)
```

Each build step gates on template conformance, pure-core unit tests, and
clean ruff, mypy strict, and pytest with the coverage floor held.

## Data Storage

One owned table: `datasource_catalog_snapshot` on the investigations chain
(tenant RLS), holding the fingerprinted catalog snapshot per
(tenant, datasource). This is the single recorded exception to the
no-owned-persistence row for this component; the fingerprint is the concrete
invalidation trigger the caching contract demands, so the table holds a
triggered snapshot, never an untriggered cache. No boundary cache: every query
still hits the tenant system live; only the catalog shape is snapshotted.

## Diagnostic queries

Failure rows come from the tenant database itself, never from a model
guessing SQL. The planner (`src/inquest/runtime/diagnostics.py`) takes a slim
`DiagnosticQuestion` (tenant, datasource, query terms, touchpoint refs,
budgets) and renders SQLAlchemy Core off the allowlisted catalog: PK lookup,
single FK hop, recency (`ORDER BY pk DESC LIMIT n`), existence/count. No
hand-written SQL in the hot path. Guardrails admit SELECT/WITH single
statements only, identifiers must resolve to catalog tables, every table
needs its `db.read` grant, and the exact verbatim string executes
byte-for-byte — never re-rendered, never saved. Bankable `?`-only templates
persist per tenant in `diagnostic_query_bank` (investigations chain, tenant
RLS, hard cap 10000 per tenant, execution counts as attempts not successes);
reuse requires a hash match plus a catalog-fingerprint match, else re-resolve
or fail loud. Only the ROW family raises and retries (up to 5 attempts per
query, no leg cap, correctness over speed); every other family keeps the miss
discipline. MCP transport notes: Crystal speaks CRLF-framed SSE and requires
the `notifications/initialized` handshake before any request; the SSE caller
holds one GET stream per session (a second stream is a second session) and
closes pump-before-stream on teardown.
