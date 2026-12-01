# C04 — Evidence Gateway

Kind-C gateway and facade. Evidence requests plus profile grants in, qualified
evidence rows out. No owned tables; retrieval accounting rides the foundation
ledger seam, persisted when real adapters wire in.

## Boundary contract

- **Owns:** the `EvidenceGatewayPort` contract (one pull across provider
  families), the selector order policy (static families first, live systems
  last), the qualified-row envelope (tenant, family, datasource, stable ref),
  and the miss discipline (`empty`, typed `ungranted` with a separate grant
  reason, provider failures, or `partial`, never a bare empty list).
- **Does-not-own:** provider execution (C05 code/table recall, C06 log/catalog
  reads), grant definitions (C11), evidence banking and qualification beyond
  per-row grant gating (banking arrives with Wave C wiring), compiled reasoning
  context (C02).
- **Ships-as:** facade. Singleton gateway service built once; pure selector
  core with no infra imports. The grant check per row currently uses the
  `("evidence.read", datasource_id, ref)` mapping as a placeholder; Wave C
  refines it per provider when real adapters wire in.
- **Collection contract:** results expose `collected_total` rather than an
  asserted provider-wide total, plus per-family exact/lower-bound/unknown
  completeness. A family is lower-bound only when its collector reports
  truncation; unsupported completeness remains unknown. The aggregate
  `truncated` flag also includes a gateway page ceiling. Known provider failures become typed family misses while
  successful families remain in the result; unexpected programming faults are
  not normalized to absence.
- **Safety contract:** configuration diffs are independently filtered by the
  per-key `config.read` grant. Every `EvidenceRow` snippet is redacted and
  bounded at the shared envelope before serialization or context compilation.
- **Interfaces:** `interface.py` gains one port per build step
  (`EvidenceGatewayPort` first). Requests and results are never shared across
  ports.

## Physical mapping

Production code lives under `src/inquest/evidence/` (owned by this component
per the manifest's `core_package`). Pure selection lives in `selector.py`;
the port plus the in-memory implementation live in `gateway.py`; builders in
`services.py`. This directory holds the contract surface: `README.md`,
`manifest.py`, `interface.py`, `config.py`, and `tests/`.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests layout (landed)
gateway port + qualified-row envelopes + miss discipline (landed)
selector order policy: static families first, live systems last (landed)
fakes + contract tests per port (landed)
```

Each build step gates on template conformance, pure-core unit tests, and
clean ruff, mypy strict, and pytest with the coverage floor held.

## Data Storage

No domain tables. The retrieval ledger rides the foundation `LedgerPort`
seam via `@budgeted` (`operation="evidence.retrieve"`, rows = page size);
ledger persistence lands with Wave C wiring.
