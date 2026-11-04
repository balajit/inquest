# Build Blueprint — Foundation First

Status: decided foundations. Scope: the smallest independently buildable units that must exist before any C01–C13 extraction starts, plus the per-kind scaffold each later component reuses. No production business logic lives here — only boundaries, dependencies, and skeletons. Decisions ADR-001 through ADR-004 apply: distribution `inquest-platform` with import root `inquest`, knowledge in the investigations database, Temporal as the durable engine, componentize-never-lift-and-shift.

## Context

Inquest rebuilds from a predecessor inventory (C01–C13 stable) into `src/inquest` plus `components/<cNN>-<name>/`. The operating contract already fixes the hard constraints: frozen per-component config on `INQUEST_<NAME>_*`, `SecretStr` secrets, `runtime_checkable` ports with never-shared envelopes, two databases with one Alembic chain each and no cross-DB joins, Temporal activities in C01 calling other components through ports, fakes in `tests/doubles/` never in `src/`, and cross-cutting only as decorators.

## Goals / Non-Goals

Goals: name the foundation units smaller than a component. Order them by true dependency so Wave 0 can build in parallel. Define one scaffold per component kind so later phases never reinvent layout, config, or test shape.

Non-goals: no C01–C13 logic moves in this blueprint. No edge routes, no analyzers, no reasoning prompts. No database tables beyond the shared base and outbox shape. No deployment manifests.

## References

Predecessor per-file inventory and component triage (adopt / adapt / defer) reviewed for boundary scars to avoid: god bootstrap, god dependencies module, god ORM, in-`src` doubles. Reference survey of small enterprise Python libraries reviewed for layering precedent: frozen settings with fail-fast boot, zero-dependency contextvars tenant propagation, OTel-API-only telemetry with structured JSON logs, token-plus-policy security split, Tenacity-backed resiliency, and router-policy-execution-repository layering with open-closed extensions. Each pattern is re-expressed below in Inquest terms; no external names or paths carry over.

## Foundation Units (F01–F11)

Foundations live under `src/inquest/foundation/<name>/` as versioned libraries, not full components. Each ships `config.py`, `interface.py` (ports only where it defines a seam), `core/`, and `tests/`. None ships routes. Only F07 ships persistence. C13 later becomes a thin assembler over F01–F11, never a god module.

### F01 config — frozen settings root

Owns: frozen Pydantic base, `from_env()` loader convention, fail-fast boot validation, field documentation. Does-not-own: any secret values, any component defaults. Depends on: nothing (pydantic-settings only). Config surface: none — it defines the pattern every other unit follows. Every component later exposes `config.py` with a frozen model reading only its own `INQUEST_<NAME>_*` variables.

### F02 context — tenant and correlation propagation

Owns: `contextvars`-backed tenant, investigation, and correlation carriers, immutable carriers, async and thread-pool propagation helpers. Does-not-own: logging output, span creation. Depends on: nothing (stdlib only). This is the second zero-dependency root alongside F01. All later logging, telemetry, and tenancy read from here, never from globals.

### F03 logging — structured JSON line logger

Owns: one-logger-per-module factory, JSON formatter with tenant, investigation, and correlation fields, digest-and-counts discipline (never secrets, PII, tokens, or full payloads), debug-off-by-default. Does-not-own: transport, retention. Depends on: F01 (level and format switches), F02 (enrichment). Every foundation and component uses this factory; no direct `logging.basicConfig` elsewhere.

### F04 telemetry — spans and metrics, fail-open

Owns: OTel-API-only span helper and `@traced` decorator contract, closed-vocabulary attributes (booleans and enums, never raw hashes), additive fail-open metrics, separate traces-versus-metrics-versus-story discipline. Does-not-own: exporter choice, TracerProvider ownership (host bootstrap owns that). Depends on: F01, F02, F03. All later ports and Temporal boundaries open spans through here.

### F05 secrets — resolution without persistence

Owns: `SecretStr` resolution contract, environment-plus-store loader seam (store names only, never values in repo, logs, or chat), `0600` operator-file convention outside the repo. Does-not-own: config shapes, connection strings. Depends on: F01, F03, F04. Connection strings and keys never appear in repo, logs, or URLs.

### F06 resiliency — typed failures and policy

Owns: typed failure taxonomy (`timeout`, `rate_limited`, `auth_failed`, `unavailable`, `not_configured`), `@retry_typed` with jittered backoff honoring first-party `Retry-After` capped per policy, circuit breaker, rate limiter, bulkhead, auth-fails-block-the-leg rule, absence-is-not-failure `miss_reason` discipline. Does-not-own: business retry counts. Depends on: F01, F02, F03, F04. LLM or provider outages surface as typed reasoning failures that halt the turn; infra failure never disguises as epistemic abstention.

### F07 persistence base — engines, sessions, RLS, outbox

Owns: one `AsyncEngine` per process per database held in an `EnginePool`, session factory injected into repositories (repositories take sessions, never engines), shared per-database `Base`, row-level security predicate helper, per-database Alembic chain pointers, transactional outbox envelope plus idempotent consumer contract. Does-not-own: any domain table. Depends on: F01, F03, F04, F05, F06. Metadata DB holds profiles, onboarding, reference corpora. Investigations DB holds runs, evidence, hypotheses, findings, timeline, continuations, jobs, knowledge sessions and artifacts (ADR-002). No cross-DB joins.

### F08 http — singleton clients with deadlines

Owns: `ClientPool` holding singleton async clients with explicit timeouts, per-call deadline that fails closed to a typed miss, shared `ThreadPoolExecutor` bridge for blocking SDKs (never ad-hoc threads per call), one `asyncio` bridge at the entry point. Does-not-own: provider logic. Depends on: F01, F03, F04, F06. Every provider call carries a deadline; a miss records `limitation_code`, never hangs the turn.

### F09 caching — port-guarded dumb bytes at scrutinized boundaries

Owns: `KnowledgeContextCachePort`-pattern contract (dumb bytes in, bytes out, tenant-scoped keys only, explicit TTL, janitor sweep, stampede guard, negative caching only for fail-closed absence with short TTL). The port lives in `src/`; fakes live in `tests/doubles/` and are never importable from `src/`. Cache is a pass-through for processed output at a component boundary to avoid reprocessing, never a goal in itself. Does-not-own: authorization verdicts, capability verdicts, prompt-safety outcomes (never cached). Depends on: F01, F03, F04. Keys are always `(tenant_id, component_boundary, input_fingerprint)` — no content-only or cross-tenant keys. A boundary caches only when it names a concrete invalidation trigger; otherwise caching is refused no matter how expensive recomputation is. Allowed triggers, closed set: revision pin (input immutable at a pinned revision), immutable-once-computed (banked rows, derived certificates), validity expiry (domain validity window such as ACTIVE-to-EXPIRED). Dirty-cache risk is the deciding factor, not hit rate. Current rulings: C05 parse and recall results (revision pin) allowed; C09 retrieval (validity expiry) allowed; C04 qualified output allowed narrowly for already-banked rows only; C06 tenant query results refused (tenant writes outside platform visibility, no trigger); C02 compiled context refused (per-turn mutating state, no trigger).

### F10 tenancy and quota — enforcement before I/O

Owns: `@tenant_scoped` rejection contract (missing or mismatched tenant fails before any I/O), `tenant_id` threading and per-predicate assertion, quota-enforcer port plus `@quota_guarded` fail-closed exhaustion, RBAC and ABAC guard shape for later edge use. Does-not-own: product roles. Depends on: F01, F02, F03, F04. Caches never store its verdicts.

### F11 decoration and assembly — cross-cutting plus builders

Owns: the seven decorator contracts (`@traced`, `@timed`, `@tenant_scoped`, `@retry_typed`, `@quota_guarded`, `@redacted`, `@budgeted` with retrieval-ledger accounting), plus the `build_<name>_services` builder convention and thin `bootstrap/` assembler shape. Does-not-own: component logic. Depends on: F01–F10. New cross-cutting concerns become decorators with tests, never copy-pasted helpers.

## Standard packages first

Use a standard package for the mechanism and customize only the Inquest seam. Each F-unit names its default below. Custom code covers frozen envelopes, tenant scoping, `from_env()` convention, and port shapes — never a reimplementation of the wrapped library.

| Unit | Standard default | Inquest seam only |
|---|---|---|
| F01 config | `pydantic-settings` | `from_env()` naming, fail-fast boot wiring |
| F02 context | stdlib `contextvars` | immutable tenant, investigation, and correlation carriers |
| F03 logging | stdlib `logging` plus JSON formatter | field set and digest-only discipline |
| F04 telemetry | `opentelemetry-api` | `@traced` attribute vocabulary; never the SDK or exporter |
| F05 secrets | provider SDK or store client behind `SecretStr` | resolver chain and fail-closed behavior |
| F06 resiliency | `tenacity` plus a maintained breaker and limiter | typed-failure taxonomy mapped onto retry predicates |
| F07 persistence | `SQLAlchemy` 2.0 async plus `Alembic` | RLS helper, outbox envelope |
| F08 http | `httpx` async client | singleton factory with deadline |
| F09 caching | `redis-py` or equivalent client behind the cache port | tenant-scoped key contract and trigger rule |
| F10 tenancy and quota | none fits; genuinely custom policy | full unit |
| F11 decorators and builders | none; composes the rest | full unit |

Caveat: this table names defaults for the most commonly used packages only. It does not lock versions, vendors, or clients. Verify the current API against docs before implementing. A swap is allowed when the default cannot meet a stated requirement, but the swap and its reason are recorded in the design doc. The rule itself does not change: standard first, custom seam only, no hand-rolled reimplementation of a maintained library.

## Dependency DAG

```mermaid
graph TD
  F01[F01 config] --> F03[F03 logging]
  F02[F02 context] --> F03
  F01 --> F04[F04 telemetry]
  F02 --> F04
  F03 --> F04
  F01 --> F05[F05 secrets]
  F03 --> F05
  F04 --> F05
  F01 --> F06[F06 resiliency]
  F02 --> F06
  F03 --> F06
  F04 --> F06
  F05 --> F07[F07 persistence base]
  F06 --> F07
  F04 --> F07
  F06 --> F08[F08 http clients]
  F04 --> F08
  F01 --> F09[F09 caching]
  F04 --> F09
  F02 --> F10[F10 tenancy + quota]
  F04 --> F10
  F01 --> F11[F11 decorators + builders]
  F02 --> F11
  F06 --> F11
  F10 --> F11
  F07 --> C[C01-C13 components]
  F08 --> C
  F09 --> C
  F10 --> C
  F11 --> C
```

Closed reading in plain English: nothing above calls downward except through its declared port, and nothing beside calls sideways except via F01–F04. Config and context are roots. Logging and telemetry are the first derived layer. Secrets and resiliency derive next. Persistence, HTTP, and caching derive after that. Tenancy derives from context plus telemetry. Decorators compose everything. Components start only after F11 is green.

## Build Waves

```text
Wave 0 (parallel, no deps): F01 config, F02 context.
Wave 1 (needs Wave 0): F03 logging, F04 telemetry skeleton.
Wave 2 (needs Wave 1): F05 secrets seam, F06 resiliency taxonomy + retry.
Wave 3 (needs Wave 2): F07 persistence base + both Alembic chains with initial outbox revisions, F08 http pool + deadline fetch + blocking bridge, F09 cache port in src with InMemoryCache fake in tests/doubles.
Wave 4 (needs Wave 3): F10 tenancy + quota, F11 decorators + bootstrap assembler.
Gate: only then Phase 1 (C05 code intelligence first, narrow slice S1–S3 to completion, then S4–S7; C03 claim verification and C14 forensics deferred until C02 claims and C04 evidence exist to verify).
```

Each wave exits with: `ruff` clean, `mypy` no new errors, `pytest` green including contract tests (real plus fake where a port exists), and a boot probe proving fail-fast config and fail-open telemetry.

Wave 0 can start immediately. Waves 1–4 are strictly ordered; no skipping. No component extraction overlaps Wave 0–4.

## Per-Kind Scaffold Templates

Kinds are layout contracts, not code. Every kind reuses F01–F11 and the same test discipline: pure-core unit, port contract (real plus fake), golden replay where behavior pins. `tests/fixtures/` holds analyzer input and stays lint-excluded. Test doubles live in `tests/doubles/` and are never importable from `src/`.

### Kind-F: foundation library (F01–F11 themselves)

```text
src/inquest/foundation/<name>/
  config.py
  interface.py
  core/
  tests/
```

Requires: frozen `*Config` with `from_env()`, `*Port` protocols where a seam exists, pure `core/` with no infra imports. Forbids: routes, persistence, environment reads outside `config.py`, authz caching, secret logging. Tests: unit plus contract where a port exists.

### Kind-A: pure library (no I/O)

Example occupant: proof kernel. Shape:

```text
components/<cNN>-<name>/
  README.md
  manifest.py
  interface.py
  config.py
  core/
  tests/
```

Requires: boundary README (owns, does-not-own, ships-as, interfaces), manifest, protocols plus frozen envelopes only, frozen config, pure core. Forbids: persistence/, routes/, outbound HTTP, environment reads outside `config.py`. Tests: deterministic unit plus golden.

### Kind-B: stateful service (core plus persistence)

Example occupants: profiles, knowledge reference, findings, orchestration state. Shape:

```text
components/<cNN>-<name>/
  README.md
  manifest.py
  interface.py
  config.py
  core/
  persistence/
  tests/
```

Requires everything Kind-A requires plus: `persistence/` repository behind its port, migration pointer to exactly one database chain, RLS predicate on every query, outbox write where cross-scope durability matters. Forbids: routes, direct engine access from core, cross-DB joins, dual-schema readers. Tests add: repository contract against ephemeral database plus migration-upgrade smoke.

### Kind-C: gateway and facade (no own tables)

Example occupant: evidence facade with selector and retrieval ledger. Shape:

```text
components/<cNN>-<name>/
  README.md
  manifest.py
  interface.py
  config.py
  core/
  tests/
```

Requires: selector policy, retrieval-ledger accounting via `@budgeted`, typed-miss discipline (`miss_reason`, `limitation_code`), singleton-client use through F08. Forbids: `persistence/` (ledger rows belong to the investigations DB via F07 seam, never gateway-owned tables), direct provider SDK imports in core. Tests add: miss-path matrix and ledger-accounting assertions.

### Kind-D: edge (routes and surfaces)

Example occupants: REST, MCP, CLI, chat. Shape:

```text
components/<cNN>-<name>/
  README.md
  manifest.py
  interface.py
  config.py
  routes/
  core/
  tests/
```

Requires: DTO validation at the boundary, policy guards before execution, delegation to workflows or ports (no inline ORM, no domain verdicts in routers), accessibility notes where user-facing (help text, non-color cues, keyboard access, actionable errors). Forbids: `persistence/`, direct repository access from routes. Tests add: route contract with fake services plus policy-deny paths.

### Kind-E: worker and orchestration (durable execution)

Example occupant: investigation lifecycle, Temporal workflows and activities, continuations, replay. Shape:

```text
components/<cNN>-<name>/
  README.md
  manifest.py
  interface.py
  config.py
  core/
  activities/
  workflows/
  persistence/
  tests/
```

Requires: activities calling other components only through ports, idempotency keys on every mutation with replayed-outcome return, partition by tenant and investigation (never global locks), bounded per-turn budgets enforced in `core/`. `persistence/` appears only where the worker owns state; otherwise it writes through other components ports. Forbids: business logic inside workflow definitions, unkeyed mutations. Tests add: replay determinism and idempotent-retry proof.

## Data Storage in This Blueprint

No domain tables. Only F07 ships: per-database `Base`, session plumbing, RLS helper, and the outbox envelope (identity, tenant, idempotency key, timestamps, delivery state). Domain models (runs, evidence, hypotheses, findings, timeline, continuations, jobs, knowledge sessions and artifacts; profiles, onboarding, reference corpora) arrive with their owning Kind-B components in later phases, each with full model definitions and migration order at that time. Placement decided by ADR-002: knowledge lives entirely in the investigations database.

## Interfaces in This Blueprint

Only foundation seams: settings load, context carriers, JSON log factory, span helper, secret resolver, retry and breaker policies, engine and session factory, HTTP client factory, cache port, tenant and quota guards, decorator contracts, and `build_<name>_services` signatures. Component ports (evidence, reasoning, intake, correlation, findings, profiles, edge) are out of scope until their phases. REST, MCP, and CLI tables arrive with Kind-D.

## Implementation Detail (Assembly Order)

Bootstrap order is Wave 0 through Wave 4, then per-phase `build_<name>_services` wiring. One `AsyncEngine` per process per database, created in `bootstrap/`, sized per environment (dev small, prod sized to the database plan). Repositories take sessions, never engines. Every outbound client is a singleton with explicit timeouts. CPU-bound parsing batches are chunked so the loop never stalls a full turn. Hot paths later become precomputed artifacts with mtime-checked reload, never per-request rebuilds.

## Migrations

Two chains from Wave 3, both starting empty except base scaffolding and outbox envelope. Creation order is always foundation base first, then owning-component tables in phase order. No dual-schema readers at any point; when a shape changes, its code and tests migrate to the new shape directly.

## Testing Philosophy

Core prose: pure logic gets deterministic unit tests with golden fixtures where behavior pins. Contract prose: every port gets real-plus-fake contract tests; fakes live in `tests/doubles/`. Replay prose: workers prove idempotent replay and deterministic re-execution. Durable prose: persistence proves RLS predicates and migration upgrade. Edge prose: routes prove validation, guard-deny, and actionable errors. No phase closes with shims carried forward; counts reconciled.

## Documentation Plan

This blueprint is the build-order source; the architecture directory keeps boundary contracts and ADRs, the design directory keeps implementer-ready decisions per change, requirements keep observable behavior with assertable acceptance, and plans keep phase gates with exit proof. Each foundation unit gets a one-page boundary note on landing. Anything affecting a component boundary later requires an ADR before code.

## Risks / Trade-offs

### Overbuilding foundations

**Risk:** Foundations expand into frameworks with speculative seams. **Mitigation:** Each F-unit ships the smallest contract its first consumer needs; speculative ports are refused until a component phase demands them.

### Decorator sprawl

**Risk:** Cross-cutting decorators become magic that hides I/O and tenant decisions. **Mitigation:** Fixed seven-decorator vocabulary with contract tests at port and activity boundaries; new concerns arrive as decorators with tests, never inline helpers.

### Cache poisoning tenancy

**Risk:** Tenant-scoped keys leak across scopes or cache authz verdicts. **Mitigation:** Keys embed tenant by construction, authz and safety verdicts are never cached, negative caching is short-TTL absence only with janitor sweep.

## Accessibility

No user-facing surface ships in Waves 0–4. Kind-D later carries the accessibility burden: complete help text, non-color status cues, full keyboard access, and errors that state what happened and what to do next.

## What Changes Next (and What Must Be Decided First)

Docs change: this file plus the ledger; architecture data split updated per ADR-002. Decided: distribution name (ADR-001), knowledge home (ADR-002), durable engine (ADR-003), componentize-never-copy (ADR-004). Next: component dependency build map, then the implementer-ready design doc (component verdicts, DB table assignment, golden coverage map), then scaffolding plus C03 extraction on top of a green F01–F11.

