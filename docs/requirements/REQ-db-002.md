## REQ-db-002: Grant-gated live database investigation with scoped binding

Status: accepted

Behavior: An operator binds a named datasource to a verified connection once, scopes which schemas and tables the tenant may investigate, and every later investigation establishes live answers through scoped catalog, key-table ranking, diagnostic planning, grant checks, and direct dependency validation. Routing hints order fan-out only and never establish answers by themselves. Unverified connections never serve evidence; unscoped pulls never run unbounded; denied tables fail closed with a named reason.

Acceptance:

- [ ] Binding a datasource with an unreachable or unauthorized connection refuses closed with a named denial and records no catalog snapshot.
- [ ] Binding a reachable connection records a scoped schema map plus a timestamped catalog snapshot limited to the approved schemas and tables; refresh uses TTL or explicit force.
- [ ] An investigation over a bound datasource establishes answers from the scoped snapshot plus mined code signals plus asserted owns: it returns grant-gated rows plus per-table misses for denied tables, with join and ranking work derived from the catalog foreign-key graph rather than from hint text.
- [ ] Routing hints help ordering only: the same pull with hints disabled still establishes the same rows when nothing truncates, and hints change consult order plus cap survival only, never admissibility.
- [ ] An investigation over an unbound or ungranted datasource returns an explicit miss naming the binding or grant gap, never an empty silent page and never a bare 500.
- [ ] Every executed statement is a single allowlisted SELECT with bound parameters only; raw text execution is unrepresentable in the tested path.

Non-requirements: New database dialects beyond the two live adapters, write-back investigation actions, cross-tenant catalog sharing, and automatic credential rotation are explicitly out.

Traces to: `docs/design/db-live-investigation.md`, components `c06-runtime`, `c04-evidence-gateway`, `c12-edge`, `tests/integration/test_evidence_diagnostic_db.py`.
