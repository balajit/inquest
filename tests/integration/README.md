# Integration tests: runtime verification through a running server

These tests prove the wired system, not the units. Each spins up a real
FastAPI + uvicorn server in-process and talks HTTP to it, with real backends
where it matters and fakes only where a backend does not exist yet.

## How to run

Integration is out of the default gate. Small changes run units only:

```bash
uv run pytest -q
```

Run integration explicitly at component completion, against live backends
where available (staging ES/PG, Docker for shopboot stacks):

```bash
uv run pytest tests/integration -q
```

An explicit path still collects despite the default `--ignore`. The suite
skips gracefully when backends are absent — a *new* skip versus baseline is
a finding to chase, not background noise.

## What runs against what

| Test module | Server | Backend | Faked |
|---|---|---|---|
| `test_code_routes.py` | real | real fixture checkout on disk (`tests/fixtures/c05/sample-python`) | — |
| `test_logs_routes.py` | real | live staging Elasticsearch (`:5660`), scratch index per test | — |
| `test_catalog_routes.py` | real | live staging Postgres (`:5552`), **read-only** catalog reflection | snapshot store (sqlite), grants |
| `test_evidence_routes.py` | real | preloaded in-memory gateway rows | gateway fan-out shapes |
| `test_evidence_fanout.py` | real | real C05 checkout plus scripted log/catalog; CONFIG over a real sqlite snapshot store with an inline config corpus | live ES/PG clusters |
| `test_evidence_triage_crosscheck.py` | real | tmp checkout + live ES scratch index + live PG scratch tables | shared staging state |
| `test_evidence_triage_shopboot.py` | real | bootable Spring Boot stack (own PG + ES + app) | shared staging state |
| `test_evidence_triage_shopboot_mcp.py` | real | shopboot stack + Crystal postgres-mcp sidecars (stdio and SSE) | shared staging state |
| `test_reasoning_turn_live.py` | real | shopboot stack + Crystal stdio, loop drives six scripted turns | shared staging state |
| `test_operator_onboarding.py` | real | scratch PG databases (meta/inv/ds, created + dropped) plus real git checkout via clone double | db credential backend (in-memory Bao double), GitHub (clone double) |
| `test_failure_paths.py` | real | unreachable ports, denied grants, malformed bodies | — |

Rules that keep this suite honest as it grows:

- **New route → new test module**, following the existing per-family shape.
  Shared setup lives only in `conftest.py` (`running_server`, `es_index`,
  `pg_dsn`, `snapshot_pool`, `make_app`).
- **Live backends are probed, never assumed.** Fixtures skip with a reason
  when ES/PG is unreachable. No committed test writes to shared staging
  state: ES gets a uuid-suffixed scratch index that is always deleted;
  Postgres is only ever reflected, except `inquest_it_*` scratch tables that
  are always dropped in a `finally`.
- **Every failure path gets a test.** A new error kind or refusal mode must
  arrive with an assertion on its HTTP mapping — a miss without a test
  is not merged.
- **Preloaded rows cover gateway shapes; fan-out covers wiring.**
  `test_evidence_routes.py` seeds the in-memory gateway directly, one row
  per family (CODE, TABLE, CATALOG, CONFIG, LOG, ROW).
  `test_evidence_fanout.py` runs the fanned-out gateway over a real C05
  checkout with scripted log/catalog families; live ES/PG clusters stay
  behind their own route tests.
- **Fixture catalog agreement is explicit.** `tests/fixtures/c06/shop_schema.sql`
  mirrors the `_QUERIES` domain used across C05 unit tests. `test_ddl_*`
  asserts the static DDL links the same ops the live catalog would serve.
- **Routing graph tools are in-process and unit-proven; no HTTP surface.**
  `repos.list/get`, `owns.lookup`, `services.list`, `routes.by_path/neighbors`,
  `edges.unresolved`, `tables.for_repo/hubs`, and terminal `submit_repo_ranking`
  run as pure functions over cached rows in `RepoGuidingAgent.route` (5-turn max,
  TOOL-role results, google excluded). Unit coverage lives in
  `tests/routing/test_repo_guiding.py`; no route test needed until an MCP
  transport lands.
- **Repository registry persistence is sqlite-proven; live RLS stays deferred.**
  `tests/registry/test_registry_persistence.py` covers upsert, replay, and
  tenant scoping against sqlite `create_all`. The `repository_registry` RLS
  policy itself has no live-PG proof yet — a live-backed registry test lands
  with the first route or onboarding surface that writes it.
- **Triage cross-check is live end to end.**
  `test_evidence_triage_crosscheck.py` builds a tmp checkout whose DDL claims
  three tables, creates two of them as `inquest_it_*` scratch tables in
  staging PG, and pulls one tenant query through the fanned-out gateway over
  the live ES scratch index plus the live catalog. The ghost table (claimed
  static, absent live) misses per family; the other tenant's identical log
  line stays invisible. Scratch PG tables are `inquest_it_*`-prefixed and
  always dropped in a `finally`, mirroring the ES scratch-index convention.
  The gateway `catalog_table_allowlist` scopes which reflected tables become
  rows; the reflection scan itself still walks the full catalog (see cost note
  in the session log).
- **Situational stacks boot their own backends.**
  `test_evidence_triage_shopboot.py` builds and boots
  `tests/fixtures/c06/shopboot` (Spring Boot + dedicated Postgres +
  dedicated Elasticsearch, direct ES appender, no Logstash hop) on a
  uuid-suffixed docker network, manufactures a live 500 from a misspelled
  table, and tears everything down in a `finally`. Skips cleanly when Docker
  is absent. `test_reasoning_turn_live.py` reuses the same stack plus a
  Crystal stdio sidecar and runs the C02 turn loop in-process over the
  fanned-out gateway with a queued scripted provider: six turns pull live
  evidence, remember a hypothesis, then draft cited (live ROW ref), partial
  (live catalog ref plus ghost), and uncited claims, and stop on abstain.
  Citations name refs the loop pulled that same turn; replay returns the
  recorded turn without consuming the provider. Tenant `"t"` and index `logs-t-shopboot` follow the same
  contract as the shared suites. Prefer this pattern for new situations;
  shared staging stays for the per-family route tests.
- **MCP-backed diagnostic tests bring their own sidecars.**
  `test_evidence_triage_shopboot_mcp.py` reuses `shopboot_stack`, then runs
  one Crystal `postgres-mcp` container per transport under test: stdio
  spawns `docker exec` against a sidecar on the stack network, SSE runs a
  second sidecar with a published port and a first-frame health check (a
  healthy SSE endpoint holds the stream open — never expect it to close).
  The full diagnostic pull runs live against the stdio sidecar with a real
  `DbQueryBankStore`, and the typo query asserts verbatim failure text.
  One caller per test (callers bind to the creating event loop); sidecars
  stop in a `finally`. Skips cleanly when Docker is absent.
