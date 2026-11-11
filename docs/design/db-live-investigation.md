# Design: Live database investigation with verified binding and scoped pulls

Status: implemented. Verified binding routes, scoped capture intersection, key-table ranking, and active-state profile reads land per this document with route plus scan-path tests. UI binding surfaces stay follow-up work in the sibling repo. This document stays the decision record for live database investigation.

## Context

Static identification names what a checkout declares; it never connects. Live truth arrives through the database catalog adapter, which reflects tables, columns, keys, and foreign keys into the same `TableSchema` shapes the static layer builds, persists fingerprint-gated snapshots per tenant and datasource on the investigations chain, and enforces per-table grants before any row returns. A diagnostic planner resolves table, column, and relation maps from the stored snapshot first with a static DDL fallback, builds parameterized single-statement queries from allowlisted identifiers in four closed planning reasons, executes them verbatim through provider adapters with bounded retries, and banks question-shaped templates per tenant with execution counts and fingerprint revalidation. The evidence gateway fans out across provider families with selector-ordered round-robin merge, per-family timeouts, typed misses, and per-family grant mapping, with the row family last in the default order. Intake grounds table, column, and datasource references against stored snapshots plus frozen profile terms; routing resolves repository hints to gateway scope hints that reorder fan-out only.

What does not exist: a verified binding ceremony. Connection details arrive per capture call with no recorded schema scope, no human-approved table allowlist, and no first-use laziness rule, so the platform cannot distinguish identified from usable. Key-table ranking for the agentic path is unspecified, and the operator plus UI surfaces for datasource binding are missing.

Conventions inherited unchanged: frozen Pydantic shapes, `runtime_checkable` ports, one engine per process per database with sessions checked out by repositories, transactional outbox with idempotency keys, decorators at every port boundary, row-level security with `tenant_id` asserted in every repository predicate, `SecretStr` for all secret values, bounded budgets enforced before fan-out, and typed failure taxonomy with absence distinguished from breakage.

## References

- [Static database-touchpoint identification](db-static-identification.md) — declared mappings, proposals, and the review gate whose approved owns feed key-table ranking here.
- [Repo capability registry](repo-capability-registry.md) — datasource detection table and scan bounds reused for schema scoping.
- [Repo guiding agent](repo-guiding-agent.md) — scope hints as performance-only preference with hinted-equals-unhinted equality.
- [C08 vocabulary derivation](c08-vocabulary-derivation.md) — snapshot-first vocabulary assembly and profile-frozen terms.
- [Operator management](operator-management.md) — application profiles, credential storage, and review-gated activation.
- [UI architecture](ui-architecture.md) — contract-first client, tenant-session discipline, and miss-as-absence rendering.
- `src/inquest/runtime/db.py` — catalog reflection for two live dialects, fingerprint-gated snapshots, and per-table grant refusal.
- `src/inquest/runtime/diagnostics.py` — closed planning reasons, allowlisted query building, bounded retries, and query banking.
- `src/inquest/evidence/model.py` — evidence rows, closed source and miss vocabularies, and gateway port.
- `src/inquest/operator/applications.py` — application profiles with systems, credential names, and validation findings.

No `docs/dev/architecture.md` exists in the project; the architecture source of truth is `docs/architecture/` plus the design docs in this directory.

## Goals / Non-Goals

**Goals:**

- One verified binding per named datasource: connection intake at the application level, liveness verification, schema map proposal, human-approved scope, and fingerprint-pinned snapshot.
- Scoped catalog capture on every later use: namespace filter, table allowlist, ceiling guards, snapshot reuse, and drift surfacing.
- Grant-gated diagnostic pulls that return live rows plus itemized per-table misses, planned from the scoped catalog with key-table ranking on the agentic path.
- Intake and routing integration: grounded references steer planning, scope hints order fan-out, and hints never change admissibility.
- Operator routes plus UI surfaces for binding, scoping, capture, evidence, and misses, all tenant-session disciplined.

**Non-Goals:**

- New live dialects beyond the two catalog adapters.
- Write-back investigation actions: every executed statement is a read-only single SELECT.
- Cross-tenant catalog sharing or cross-database joins.
- Automatic credential rotation or vault integration.
- Chat, CLI, or MCP surfaces beyond the existing diagnostic adapters.

## Decisions

### D1: Binding lives on the application profile, and the agent reads it every turn

Think of the application profile as the agent prompt header. It says which repos, tables, terms, and connections are real for this tenant. The operator keeps editing it whenever the agent gets stuck, and the next turn picks it up.

How it works:

- The profile stores names only. The connection secret stays in the credential store under a name.
- Nothing serves rows until the binding verifies: one bounded identity query plus schema listing, then the operator approves schemas plus tables.
- Turns always read the active profile. When the operator moves an edited profile to active, all in-progress investigations use it on the next read. No profile version is stored on any investigation row; state is the only gate.

Example binding on an application profile:

```json
{
  "datasource_id": "billing-db",
  "dialect": "postgresql",
  "credential": "billing-ro",
  "schemas": ["billing"],
  "tables": ["orders", "order_item"],
  "verified": true
}
```

Example unblock flow:

```text
turn 7: agent asks for order_status, snapshot has no such table -> miss: unbound-table:order_status
operator: adds alias order_status -> orders.status to the profile vocabulary, moves profile to active
turn 8: agent reads the active profile, binds order_status to orders.status, pull succeeds
```

```python
# src/inquest/operator/applications.py (binding vocabulary sketch)
from pydantic import BaseModel, ConfigDict, Field


class DatasourceBinding(BaseModel):
    """One named connection on the profile. Names only, never secrets."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Matches grants and snapshots.")
    dialect: str = Field(description="postgresql or oracle, see catalog adapter.")
    credential: str = Field(default="", description="Credential-store name, not the secret.")
    schemas: tuple[str, ...] = Field(default=(), description="Approved schemas.")
    tables: tuple[str, ...] = Field(default=(), description="Approved tables.")
    verified: bool = Field(default=False, description="True after a passing probe.")
```

**Alternative considered:** Auto-binding on first capture call with the supplied connection. Rejected: an unreviewed scope would serve rows with no approval record and no ceiling.

### D2: Every capture enforces the recorded scope, never the caller-supplied universe

**Decision:** Catalog capture resolves the active binding first and intersects every caller parameter with it: namespace must sit inside approved schemas and table allowlist must sit inside approved tables, with no table ceiling — the estate is the working set and every admitted table is processed. Scoped captures serve filtered snapshots without overwriting the full-catalog row. Snapshot mismatch rebuilds; drift between the stored snapshot and live reflection surfaces as a validation finding. Nothing selected means nothing captured: an empty scope captures nothing and reports an explicit empty outcome.

```text
capture order: resolve active binding -> check verified -> intersect scope ->
  grant check -> snapshot reuse or bounded reflect -> active-state gate ->
  filtered serve
```

**Alternative considered:** Full-catalog reflection with post-filtering at serve time. Rejected: it reads tables the tenant never approved into memory on every pull and treats scope as a display concern rather than an access boundary.

### D3: Key-table ranking is computed from the profile, not guessed per question

The deterministic path keeps the full scoped catalog. The agent gets a small key-table list built from three profile-driven signals: foreign-key hub fan-in, mined call frequency, and the profile `owns` seed, dampened by live row counts.

Example: the profile says the checkout owns `orders`. The snapshot shows `order_item` points at `orders` twice and code calls `orders` 40 times. Rank output looks like this:

```json
[
  {"table": "orders", "score": 42.5, "reasons": ["owns", "hub:2", "call:40"]},
  {"table": "order_item", "score": 18.0, "reasons": ["hub:1", "call:12"]}
]
```

Zero-row tables drop rank but stay in the reference list. The list rebuilds when the schema or code changes, never per question. Default size is small and it never fills the token ceiling. Scope rule: record the schemas each service needs, capture only those, treat an unbounded pull as a defect.

```python
# src/inquest/code_intel/tables.py (ranking contract sketch)
from pydantic import BaseModel, ConfigDict, Field


class KeyTableRank(BaseModel):
    """One ranked key table for the agent. Advisory only."""

    model_config = ConfigDict(frozen=True)

    table: str = Field(min_length=1, description="Table name as stored in the snapshot.")
    score: float = Field(description="Hub plus frequency plus owns seed, row-dampened.")
    reasons: tuple[str, ...] = Field(default=(), description="Firing signals, e.g. hub:call.")
```

**Alternative considered:** Sending the full catalog to the model every turn. Rejected: cost grows with schema size while quality does not, and the model invents tables the tenant never approved.

### D4: Diagnostic execution stays allowlisted, parameterized, and grant-gated

**Decision:** Every live row pull plans from the scoped snapshot into the four closed planning reasons, builds one single-statement SELECT from allowlisted identifiers with bound parameters only, checks per-table read grants before execution, executes verbatim with bounded retries on retryable failures only, and returns qualified rows plus itemized misses. Raw text execution is unrepresentable in the tested path. Question-shaped templates bank per tenant with execution counts and fingerprint revalidation; verbatim pulls never persist.

```python
# src/inquest/runtime/diagnostics.py (execution contract sketch)
from pydantic import BaseModel, ConfigDict, Field


class DiagnosticAsk(BaseModel):
    """One diagnostic pull over bound datasources. Owned by the row family."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    query: str = Field(default="", description="Free-text filter on ref and snippet.")
    datasource_ids: tuple[str, ...] = Field(default=())
    limit: int = Field(default=50, ge=1)
```

**Alternative considered:** Multi-statement scripts or stored-procedure calls for complex investigations. Rejected: they break the single-statement guardrail the gateway depends on for grant mapping and audit.

### D5: The gateway composes database evidence without changing admissibility

**Decision:** The row family stays last in the default consult order with hint-ordered fan-out inside it. Routing hints reorder consult order and budget allocation only; the consulted set with hints equals the set without. Truncation survival is the performance lever: hinted tables survive caps preferentially. Misses render per family with the closed reason vocabulary, including ungranted table names and unconfigured or unbound datasource ids. Cross-family merge stays with the compiler on datasource plus casefolded table identity.

**Alternative considered:** Letting routing narrow the datasource set. Rejected: narrowing turns a wrong hint into missing evidence; reordering keeps a wrong hint to a consult-order cost only.

### D6: Intake and routing read the active profile every time

Each operation assembles what it needs from the active profile: vocabulary snapshot from stored catalogs plus approved terms, routing hints from registry `owns`, key tables from the ranking above. When the operator moves an edited profile to active, all in-progress investigations use it on the next read. No profile version is pinned anywhere.

Example: the user writes `orderId`. The active profile has term `order_id` with alias `orderId` pointing at `orders.order_id`. Intake grounds it:

```json
{"kind": "column", "value": "orders:order_id"}
```

Bare columns never ground: `offer_id` alone stays a plain term even when some table has that column, because the mention does not say which table it means. Routing turns grounded tables into scope hints in rank order. Hints order fan-out only; they never add or remove sources.

**Alternative considered:** Grounding bare columns by searching every table. Rejected: one mention cannot prove three locations.

### D7: Operator routes own binding and scope; the UI renders binding state as first-class

**Decision:** Application-level datasource routes own the ceremony: propose schemas, approve scope, verify connection, capture or refresh the scoped snapshot, and surface validation findings. Evidence and catalog routes stay thin delegations with tenant-session enforcement. The UI adds datasource binding to the application workspace beside repository capture: binding status, schema map approval, scoped capture controls, evidence rows grouped by source with misses as absence cards, and grant-guidance cards naming the missing capability. Tenant switching stays a new session context; query caches key on tenant first.

**Alternative considered:** Hiding binding inside the evidence page as an inline form. Rejected: it mixes control-plane onboarding with data-plane investigation and lets an unbound pull look like an empty answer.

## Data Storage

No new tables. The profile rows you already have carry the new fields:

- Application profile `systems` entries carry binding dicts: `datasource_id`, `dialect`, `credential` name, `schemas`, `tables`, `verified`. Example row value:

```json
{"datasource_id": "billing-db", "dialect": "postgresql", "credential": "billing-ro",
 "schemas": ["billing"], "tables": ["orders", "order_item"], "verified": true}
```

- Repository rows carry `owns` plus `datasources`, e.g. `owns: ["orders", "order_item"]`.
- Tenant profile rows carry the approved `vocabulary` block, e.g. term `order_id` with alias `orderId` pointing at `orders.order_id`.
- Catalog snapshots stay keyed by tenant plus datasource. Query bank stays per tenant with caps.

Patch paths are the real-time seam: patch the application profile scope, patch the registry `owns`, put the profile vocabulary block. Each write moves through `draft` to `active`. Operations read the active profile; they never cache it and never store a profile version.

## Data Structures

Inputs and outputs stay separate. Shapes the agent reads each operation:

```python
# per-operation read set (all live reads, no caching across operations)
profile = profiles.get_active(tenant_id, name)  # must be active, else fail closed
vocab = vocabulary.snapshot(tenant_id, profile)  # terms + tables
ranks = rank_key_tables(scoped_snapshot, calls, profile.owns)
hints = resolve_scope(tenant_id, repo_hints)  # ordering only
```

`DatasourceBinding` lives with the application profile values. Catalog, diagnostic, evidence, frame, and scope-hint shapes stay unchanged. Key-table ranks are transient values, logged by counts, never banked.

## Interfaces

| Surface | Method and path | Request | Response | Notes |
|---|---|---|---|---|
| Operator | `POST /v1/operator/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/propose` | Binding draft with credential name | Schema map with table counts | Admin or root; reads live schemas, writes nothing |
| Operator | `POST /v1/operator/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/approve` | Approved schemas plus tables | Verified `DatasourceBinding` | Admin or root; verification probe must pass |
| Operator | `POST /v1/operator/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/verify` | Datasource id | Verified flag | Admin or root; bounded identity query |
| Gateway | `POST /v1/catalog/capture` | `DatabaseCatalogRequest` | `DatabaseCatalogResult` | Existing; intersects binding scope inside |
| Gateway | `POST /v1/evidence/retrieve` | `EvidenceRequest` | `EvidenceResult` | Existing; row family grant-gated with misses |
| Gateway | `POST /v1/code/search` | `CodeSearchBody` | `CodeSearchResult` | Existing; corpus is server-side checkout |
| Gateway | `POST /v1/logs/search` | `LogSearchRequest` | `LogSearchResult` | Existing; tenant-scoped indices |
| Builder | `build_db_database_catalog_service` | Pool plus grants plus config | Catalog port | Existing; no signature change |
| Builder | `build_evidence_gateway_services` | Adapters plus ledger | Gateway port | Existing; row family wiring unchanged |

Error responses follow the edge handlers: typed 400 for unknown credential, unapproved scope, or unclonable binding; 403 with the access-reason vocabulary for membership refusals; 404 for unknown tenant, application, or datasource; 502 for provider enumeration failure; 504 for exceeded deadlines. Expected absences (unbound datasource, denied table, empty rows with misses) return 200 with explicit miss reasons, never bare 500 and never silent empty pages.

## Implementation Detail

Assembly order: binding values plus application systems vocabulary → propose schemas over live reflection bounds → verify probe with typed denial → approve scope with active-state gate → scoped capture with intersect plus ceilings plus snapshot reuse → key-table ranking over scoped snapshot plus mined calls plus asserted owns → diagnostic planning with grant checks → gateway row-family wiring with hint ordering → intake grounding plus routing preference → operator routes with thin delegation → UI binding plus evidence surfaces.

```mermaid
graph TD
    P[Application profile] --> B[Bind: credential name plus scope draft]
    B --> V[Verify probe]
    V --> S[Schema map proposal]
    S --> H[Human approval]
    H --> C[Scoped catalog snapshot]
    C --> K[Key-table ranks]
    C --> G[Vocabulary snapshot]
    K --> R[Routing scope hints]
    G --> F[Framing grounding]
    C --> D[Diagnostic planner]
    D --> E[Gateway row family]
    R --> E
    F --> E
    E --> U[UI rows plus misses]
```

Each boundary carries the observability contract: one debug line at entry with tenant, datasource, and counts, one info landmark at exit with rows, tables, and fingerprint, warnings on refusals and degraded paths, tracebacks on every except path. No secrets, tokens, connection strings, payloads, or raw query text in any message: counts, bounded name lists, and digests only. Port-logging tests extend for every new boundary with one debug plus one terminal line asserted.

## Migrations

None. No tables, no chains touched. Binding keys are additive inside existing JSON vocabularies; catalog, profile, and query-bank rows keep their shapes.

## Testing Philosophy

Core prose: pin binding verification with scripted live adapters over fixture schemas, asserting verified flags, snapshot identity, and named denials for unreachable or unauthorized connections. Pin scope intersection with synthetic bindings, asserting out-of-scope namespaces and tables never reach reflection. Pin key-table ranking with fixture foreign-key graphs plus mined call counts, asserting zero-row dampening and flexible sizing without ceiling fills. Contract prose: assert catalog, diagnostic, gateway, vocabulary, and routing ports against scripted fakes plus real services over the same fixtures. Replay prose: assert identical pulls replay byte-equal rows and identical binds return recorded outcomes. Durable prose: assert snapshot reuse by snapshot identity, drift surfacing with both snapshot ids, active-profile reads with no cached copy, and tenant isolation with no cross-reads. Edge prose: assert operator routes refuse unknown credentials, unverified bindings, non-active profiles, and foreign tenants with typed errors, and assert evidence pulls over unbound datasources return explicit misses. Golden prose: assert the registry snapshot pins mapping-kind growth and the scan database section pins proposal shape.

## Documentation Plan

`docs/design/db-live-investigation.md`: this document. Audience is implementers and reviewers. It is the decision record for verified binding, scoped capture, key-table ranking, diagnostic execution, gateway composition, and operator plus UI wiring. It stays current through the build; any deviation lands here first.

`docs/design/operator-management.md`: gains a forward pointer where application profiles end, naming the binding ceremony and the systems vocabulary keys. Audience is implementers. One paragraph, no restructuring.

`docs/design/ui-architecture.md`: gains a forward pointer where evidence rendering ends, naming the datasource binding workspace and miss-as-absence cards. Audience is UI developers. One paragraph, no restructuring.

`docs/design/repo-guiding-agent.md`: gains a forward pointer where scope hints end, naming key-table ranks as the database-backed signal. Audience is implementers. One paragraph, no restructuring.

`docs/plans/recommendations.md`: the two database ledger entries move from open to implemented with gate counts at build. Audience is session continuity. No entry left without a status.

`tests/integration/README.md`: gains the live database matrix story on adapter landing. Audience is developers. States what the live pull proves and what stays scripted.

## Risks / Trade-offs

### Unbounded pulls on wide schemas

**Risk:** A scoped capture approved too broadly reflects hundreds of tables on every investigation and burns turn budgets before reasoning starts.

**Mitigation:** Namespace plus allowlist intersection with ceilings applies before reflection; key-table ranks keep the agentic path small; nothing selected captures nothing by explicit rule.

### Stale snapshots ground yesterday nouns

**Risk:** Stored snapshots lag live schemas, so framing grounds a renamed table while the live pull denies it.

**Mitigation:** Fingerprints ride every log line and every validation finding; grounding names tables but never reads rows, so staleness cannot leak data; freshness policy stays with capture, and drift surfaces as an itemized finding.

### Credential handling widens the blast radius

**Risk:** Connection secrets pass through more layers once binding exists, increasing leak surface.

**Mitigation:** Secrets ride the existing credential store only, referenced by name everywhere else; findings, logs, proposals, and snapshots carry names and kinds only; redaction stays at the boundary where values leave.

### Dialect quirks break portable planning

**Risk:** Identifier quoting, case folding, and system-schema filtering differ between live dialects and the portable planner misplans.

**Mitigation:** Planning builds from allowlisted identifiers with dialect-aware rendering tested per adapter; system schemas stay excluded by closed lists; unrecognized types record explicit nulls with warnings rather than guessed mappings.

### Wrong key tables misorder but never hide

**Risk:** A misranked key-table set pushes the answer table late in consult order and wastes budget.

**Mitigation:** Hints reorder only; the consulted set is identical with and without hints, so the worst case equals today's cost. Hint-hit attribution measures the ranking in production.

## Accessibility

Operator binding surfaces carry the platform accessibility obligations: complete help text, non-color status cues for verified, unusable, and drift states, full keyboard access to schema approval and capture controls, and errors that state what happened and what to do next. Evidence surfaces keep the existing miss-as-absence cards with live-region row and miss counts. No status is conveyed by color alone.
