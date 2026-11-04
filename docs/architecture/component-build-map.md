# Component Dependency Build Map

Status: proposed. Date: 2026-11-02. Grounded in `docs/reference/IAP-component-inventory.md` (per-file responsibility rows) and `docs/reference/IAP-components.md` (layer arrows and hard-boundary seams). This file adds the dependency order; it moves no code. ADR-004 applies throughout: rebuild to template, never lift-and-shift.

## How to read this map

An edge `A --> B` means A cannot be completed before B exposes its port contract, because A calls B through that port at runtime or in tests with a fake. Cycles are broken by port ownership: the consumer defines the port, the producer implements it, and the consumer builds first against a fake. Foundations F01–F11 (see `docs/plans/build-blueprint.md`) are prerequisite to everything below.

## Reference groups to C IDs

| C ID | Responsibility | Reference signal |
|---|---|---|
| C03 | Claim verification (deferred build) | Single-checker grounding verdicts; no certificates, no dual-checker |
| C14 | Forensics proof (deferred, stub port now) | Certificates, independent checker, drift detection; built on demand |
| C05 | Code intelligence | Parsers, resolvers, graph, BM25 recall, sidecar shapes; repo checkout in, facts out |
| C06 | Runtime state | Log, state, runtime, probe, and broker adapters over tenant systems |
| C11 | Profile and onboarding | Profile schema, lifecycle, probes, dispatch, grants, advisory inputs |
| C04 | Evidence gateway | Facade, provider selector, qualification, retrieval ledger |
| C02 | Reasoning core | Turn loop, planner, memory, context compiler, provider adapters |
| C08 | Intake and triage | Fingerprinting, batch intake, job kinds, disposition |
| C09 | Knowledge and reference | Capture, retrieve, janitor, reference docs, chat backing |
| C10 | Findings and reporting | Finding lifecycle, clusters, aggregate reports, verdict rendering |
| C07 | Correlation and topology | Correlation engine, timeline, journey, ownership and attribution |
| C01 | Orchestration | Workflows, activities, continuations, replay, budgets |
| C12 | Edge | REST, MCP, CLI, chat surfaces |
| C13 | Foundations assembler | Thin composition over F01–F11, messaging and scheduling included |

## Depends-on table

| Component | Depends on | Port direction |
|---|---|---|
| C03 | F01–F04 only, deferred until C02/C04 exist | Defines grounding ports, implements none external |
| C14 | none, deferred with stub port | Stub ForensicsPort only; no core logic until a forensics use case lands |
| C05 | F01–F09 | Defines code-search ports, reads checkouts through F08; boundary cache allowed on revision pin |
| C06 | F01–F10, C11 grants, F07 investigations chain for one snapshot table | Implements evidence ports defined by C04; reads profile grants defined by C11; adapters only, plus exactly one owned table (`datasource_catalog_snapshot`): the content fingerprint is the concrete invalidation trigger the caching contract demands, so this is a triggered snapshot, not an untriggered cache |
| C11 | F01–F10, F07 metadata chain | Defines grant and profile ports; owns metadata tables |
| C04 | C05, C06 via ports, C11 grants, F07 investigations chain for ledger | Defines evidence ports; consumes code and runtime adapters as implementations; boundary cache allowed narrowly for already-banked rows only |
| C02 | C04, C03, C11, F09 cache | Calls gateway for evidence, proof kernel for verdicts, profiles for scope; no compiled-context cache (no invalidation trigger) |
| C08 | C11, C01 workflow ports | Reads templates and grants; dispatches through orchestration ports |
| C09 | C02 outputs, C11 scope, F07 investigations chain, F09 cache | Captures concluded runs; retrieval gated by validity and grants; boundary cache allowed on validity expiry |
| C10 | C03, C09, F07 investigations chain | Clusters verified conclusions; reports bind taxonomy revisions |
| C07 | C05, C06, F07 investigations chain | Joins static topology with runtime boundary evidence |
| C01 | C02, C03, C04, C07, C08, C09, C10, C11 through ports | Workflows call application services only via ports; owns durable state only |
| C12 | C01, all read models via ports | Routes validate and delegate; never touch repositories directly |
| C13 | F01–F11 | Assembler only; owns no domain logic |

Cycle notes: C04 versus C06 is resolved by C04 defining the evidence ports first with an in-memory fake, then C06 implementing them. C08 versus C01 is resolved by C08 defining intake service ports first, then C01 orchestrating through them. C02 versus C04 is resolved by C04 ports first, then C02 reasoning against fakes.

## Dependency DAG

```mermaid
graph TD
  F[Foundations F01-F11 green] -.-> C03[C03 claim verification<br/>deferred until producers exist]
  F -.-> C14[C14 forensics proof<br/>stub port only]
  F --> C05[C05 code intelligence]
  F --> C11[C11 profile + onboarding]
  C05 --> C06[C06 runtime state]
  C11 --> C06
  C05 --> C04[C04 evidence gateway]
  C06 --> C04
  C11 --> C04
  C04 --> C02[C02 reasoning core]
  C11 --> C02
  C11 --> C08[C08 intake + triage]
  C02 --> C09[C09 knowledge + reference]
  C11 --> C09
  C09 --> C10[C10 findings + reporting]
  C05 --> C07[C07 correlation + topology]
  C06 --> C07
  C02 --> C01[C01 orchestration]
  C04 --> C01
  C07 --> C01
  C08 --> C01
  C09 --> C01
  C10 --> C01
  C11 --> C01
  C01 --> C12[C12 edge]
  C02 -.-> C03
  C02 -.-> C14
  C10 -.-> C03
```

Dotted edges are deferred: C02 and C10 call C03/C14 only once those land.

Plain-English edge check: foundations feed C03, C05, and C11 in parallel. Adapters (C06) need code facts and grants before they are meaningful. The gateway (C04) needs adapters plus grants before it can select and account. Reasoning (C02) needs evidence, proof, and scope before its first turn is testable. Intake needs grants and workflow ports. Knowledge needs reasoned runs. Findings need verified conclusions. Topology needs static plus runtime evidence. Orchestration needs every service port. Edge needs everything.

## Build waves

```text
Wave A (after foundations): C05, C11 — mutually independent, build in parallel.
  C05 builds narrow-slice first (S1 model, S2 parse, S3 search port) to completion,
  then S4 facts, S5 graph, S7 table links, S6 traversal.
  C03 claim verification and C14 forensics stay deferred until C02 claims
  and C04 evidence exist to verify against real shapes.
Wave B: C06 (needs C05 + C11 ports), C04 interfaces first (ports + fakes, needs C05 + C11).
Wave C: C04 wiring to real C06 adapters, C02 (needs C04 + C11; runs unverified until C03 lands), C08 (needs C11 + C01 ports sketched).
Wave D: C09 (needs C02 + C11), C10 (needs C09; verified-conclusion clustering waits on C03), C07 (needs C05 + C06).
Wave E: C01 (needs all service ports), then C12 (needs C01 + read models).
C13 grows each wave as the assembler, never as a feature branch.
Note (integration session): C12's gateway routes landed early as test-serving scaffolding for the integration suite — product edge surfaces (MCP, CLI, chat) stay in Wave E.
```

This preserves dependency order (search and profiles first, edge last) while making the C06 and C11 dependencies explicit: C11 moves earlier than the old phase plan implied, C06 is named instead of assumed inside the gateway, and C03/C14 wait until producers exist.

## Per-component kind

| Component | Kind | Persistence | Routes |
|---|---|---|---|
| C03 | Kind-A pure library, deferred build | none | none |
| C14 | Kind-A stub (interface only), deferred | none | none |
| C05 | Kind-A pure library, boundary cache on revision pin | none owned | none |
| C06 | Kind-C adapters plus one snapshot table (recorded exception) | `datasource_catalog_snapshot` on the investigations chain; fingerprint-triggered, not cached query results | none |
| C11 | Kind-B stateful service | metadata DB | none |
| C04 | Kind-C gateway and facade | ledger via investigations chain seam, no owned tables; boundary cache narrowly for banked rows only | none |
| C02 | Kind-B stateful service (memory, planner state) | investigations DB; no compiled-context cache | none |
| C08 | Kind-B stateful service | investigations DB (batches, jobs) | none |
| C09 | Kind-B stateful service | investigations DB (sessions, artifacts); boundary cache on validity expiry | none |
| C10 | Kind-B stateful service | investigations DB (clusters, reports) | none |
| C07 | Kind-B stateful service | investigations DB (snapshots, edges) | none |
| C01 | Kind-E worker and orchestration | durable state only | none |
| C12 | Kind-D edge | none | REST, MCP, CLI, chat |
| C13 | Kind-F assembler | base plus outbox only | none |

Kind definitions live in the foundation blueprint. No component changes kind without an ADR.

## Gates

Each wave exits with template conformance (manifest, interface, config, core, persistence only where the table allows, tests), `ruff` clean, no new `mypy` errors, `pytest` green including port contracts with real plus fake, and counts reconciled against the reference inventory by responsibility rather than by path, per ADR-004. No phase closes with shims carried forward.
