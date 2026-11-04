# C11 — Profile and Onboarding

Kind-B stateful service. Tenant profiles, grants, probe definitions, dispatch
intents, and advisory inputs; persistence lives in metadata tables.

## Boundary contract

- **Owns:** profile schema and lifecycle (tenant-scoped identity, subject
  systems, boundaries, revision pins), grant definitions and checks
  (capability, scope, limits, validity), probe definitions and result
  evaluation, dispatch intent records, advisory inputs, metadata tables.
- **Does-not-own:** tenant enforcement (foundation tenancy), probe execution
  (runtime adapters), orchestration and scheduling (C01), evidence banking
  and qualification (C04).
- **Ships-as:** stateful service. Metadata DB with row-level tenant isolation;
  no boundary cache (no invalidation trigger).
- **Interfaces:** `interface.py` gains one port per build step
  (`ProfilePort`, `GrantPort`, `ProbePort`). Requests and results
  are never shared across ports.

## Physical mapping

Production code lives under `src/inquest/profiles/` (owned by this component
per the manifest's `core_package`). This directory holds the contract
surface: `README.md`, `manifest.py`, `interface.py`, and `tests/`
(`config.py` arrives with the first settings).

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, tests layout (landed)
profile model + lifecycle (landed)
grants: capability/scope/limits/validity + grant port (landed)
probes: definitions + probe port (landed; execution stays with adapters)
dispatch: intent records (landed)
advisory inputs (landed)
persistence: metadata tables, row-level isolation, migration (landed)
fakes + contract tests per port (landed)
database-backed ports: sync bridge plus DB stores, contract-tested on sqlite (landed)
```

Each build step gates on template conformance, pure-core unit tests, and
clean ruff, mypy strict, and pytest with the coverage floor held.

## Data Storage

Metadata tables (`tenant_profile`, `capability_grant`, `probe_definition`,
`probe_run`, `dispatch_intent`, `advisory_input`), owned by this component
on the metadata chain. Every tenant row carries `tenant_id`; row-level
isolation enforced and tested, including a live-gated PostgreSQL test.
Relationships between rows are enforced in services, not the database.
No boundary cache: grants and profiles are evaluated per call.
