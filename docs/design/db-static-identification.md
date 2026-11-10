# Design: Static database-touchpoint identification for Java and Python

Status: implemented. Java and Python mapping extractors land per this document with fixture sweeps over real framework variations plus registry goldens; scan proposes through `build_proposal` on the operator scan route. This document stays the decision record for static identification.

## Context

The capability registry is self-describing: each extractor carries a `SUPPORTS` descriptor and `build_registry` aggregates them into a content-hash versioned snapshot. The repo-scan probe walks one checkout under fixed bounds and reports presence per category plus datasource kinds, JNDI names, and unrecognized schemes. A datasource detector over merged configuration entries already names ten kinds from URL schemes, driver classes, and key names, carrying kind plus key only and never values. A static DDL parser builds `TableSchema` catalogs with columns, primary keys, and foreign keys, and links embedded-SQL operations against that catalog with a linked and unlinked split. Fact resolvers for Java and Python already emit call edges, field accesses, and embedded-SQL table operations with resolved, partial, and unresolved certainty.

What does not exist: framework mapping extraction. Annotation-mapped entities, repository interfaces with derived query names, template and manager call shapes, mapper XML, persistence descriptors, migration changelogs, and model classes are all visible in checkouts today but unnamed by any extractor. The scan report therefore proposes datasource kinds and raw table touches but cannot say which declared mapping owns them, so review cannot approve a precise owns list and vocabulary cannot ground framework-declared names.

Conventions inherited unchanged: frozen Pydantic shapes, `runtime_checkable` ports, bounded checkout reads with sorted traversal and skip accounting, secret redaction by key shape at the boundary where values leave, content digests and counts in logs never payloads, tenant-scoped everything, deterministic pure functions with golden fixtures under `tests/fixtures/`.

## References

- [Repo capability registry](repo-capability-registry.md) — `SUPPORTS` descriptors, `build_registry`, `scan_repo_capabilities`, `check_coverage`, and the datasource detection table this design extends with framework signals.
- [Repo guiding agent](repo-guiding-agent.md) — curated registry shape, `owns` grounding, top-k with reasons, and the hint contract that consumes approved owns.
- [C08 vocabulary derivation](c08-vocabulary-derivation.md) — profile-frozen checkout terms, exact-then-normalized binding with a floor, and the proposal flow this design feeds with framework-declared names.
- [Operator management](operator-management.md) — application profiles, review-gated activation, and the scan-proposes plus human-disposes rule reused below.
- `src/inquest/code_intel/resources.py` — configuration reader, datasource detector, secret redaction, and placeholder resolution.
- `src/inquest/code_intel/tables.py` — DDL catalog merged with synthesized entity hubs under DDL precedence, operation linking, hub ranking, and link-table demotion.
- `src/inquest/code_intel/java/entity_binding.py` — JPA/Hibernate findings folded into TableSchema hubs with the two-phase naming chain; see D7.
- `src/inquest/code_intel/java/boundary.py` — current Java server, client, bean, and path extraction this design extends.
- `src/inquest/code_intel/python/boundary.py` — current Python server and call-site extraction this design extends.

No `docs/dev/architecture.md` exists in the project; the architecture source of truth is `docs/architecture/` plus the design docs in this directory.

## Goals / Non-Goals

**Goals:**

- Name every database touchpoint a checkout declares, for Java and Python, across all currently supported servers, clients, configuration formats, datasource kinds, DDL shapes, and doc annotations.
- Produce review-ready proposals: datasource kinds with keys, entity and model to table bindings, repository to table links, migration table mentions, and connection acquisition sites, each with file and line provenance.
- Keep the no-connection rule absolute: values, hosts, and credentials never leave the file they were read from.
- Feed existing consumers unchanged: registry `owns` plus `datasources`, scan report fields, vocabulary terms, and routing reference grounding.
- Pin support growth in the registry snapshot golden so each new framework mapping is a reviewable diff.

**Non-Goals:**

- Live connection, credential storage, catalog reflection, row retrieval, or verification verdicts.
- New language servers, clients, or configuration formats beyond what the registry already claims.
- Object-relational runtime behavior: laziness, caching, flush ordering, or transaction semantics.
- Automatic registry writes: proposal is machine output, approval is the existing profile and registry put path.
- New edge routes, chat surfaces, or CLI commands.

## Decisions

### D1: Framework mappings are new extractor findings, not a new component

**Decision:** Database framework knowledge lands as additive findings inside the existing code-intelligence package, beside the current boundary, facts, resources, and table-link modules. Each language gains one mapping module with a `SUPPORTS` addition naming the framework kinds it understands. Findings are frozen values carrying kind, table, column, declaring symbol, source path, and line. No new component, no new port family, no new persistence.

```python
# src/inquest/code_intel/db_mapping.py (contract sketch, never production logic)
from pydantic import BaseModel, ConfigDict, Field


class DbMappingFinding(BaseModel):
    """One declared database touchpoint. Names only, never values."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(description="Closed mapping kind, see D2.")
    table: str = Field(default="", description="Table name as declared, empty when unknown.")
    column: str = Field(default="", description="Column name as declared, empty when unmapped.")
    symbol: str = Field(default="", description="Declaring class, interface, or function.")
    path: str = Field(min_length=1, description="Repo-relative source file.")
    line: int | None = Field(default=None, description="1-based line, when known.")
    signal: str = Field(description="Framework signal, e.g. entity-annotation.")
```

**Alternative considered:** A standalone database-mapping component with its own ports and tables. Rejected: it would duplicate the checkout reader, the bounded-walk discipline, and the review path the registry already owns, creating two sources of database truth.

### D2: Closed mapping-kind vocabulary covering Java and Python frameworks

**Decision:** Findings use one closed vocabulary. Java kinds cover annotation-mapped entities, repository interfaces, template and manager call shapes, mapper XML, persistence descriptors, and migration changelogs. Python kinds cover declarative and Django models, manager and raw call shapes, engine and settings wiring, and migration mentions. Anything outside the vocabulary is unrepresentable by construction and lands as a visible gap, never as a guessed kind.

```text
Java: entity-table, entity-column, entity-id, embeddable, join-column,
  join-table, secondary-table, inheritance, repository-table,
  template-sql, manager-query, mapper-statement, persistence-unit,
  migration-table, config-datasource, jndi-name, ddl-table
Python: model-table, model-column, manager-query, raw-sql,
  engine-url, settings-database, migration-table, config-datasource,
  ddl-table
```

Findings carry the declared table plus, when declared, the owning schema,
the catalog naming the datasource, the association target table and column,
the inheritance or naming strategy marker, and the declared field type.
Empty means undeclared, never unknown — unknowns ride the separate list.

Supported-framework coverage, stated plainly:

- Java servers `spring-mvc` and `jax-rs`: route-adjacent persistence calls resolve through declared types; path templates never contribute table names.
- Java clients `microprofile-restclient`, `feign`, `rest-template`, `bean`, `soap`: client declarations are connection-acquisition context only; they never emit table findings by themselves.
- Python servers `fastapi`, `starlette`, `flask`, `aiohttp`: handler-level session and engine uses resolve through imports; route decorators never contribute table names.
- Python clients `httpx` and `requests`: out-of-process calls never emit table findings.
- Configuration formats `properties` and `yaml`: datasource detection stays with the existing detector; this design adds persistence-descriptor and settings shapes, not new formats.
- Datasource kinds: the ten detected kinds plus `jndi` plus unrecognized tokens; no new kind without a detector-table row and a golden.
- DDL dialect `generic-create-table`: table, column, and foreign-key findings only; indexes, checks, triggers, and views stay out.
- Doc annotations `springfox`, `microprofile-openapi`, `springdoc-hidden`: documentation hints never emit table findings.
- Visible-unparsed languages and messaging stay visible-unparsed: this design names no Go, JavaScript, TypeScript, Kotlin, C#, Rust, Ruby, PHP, Scala, or Swift database mapping, and no messaging topology.

**Alternative considered:** One open string kind per framework annotation. Rejected: open strings let each extractor invent vocabulary and break the registry union that planning depends on.

### D3: Java annotation and repository derivation without type-system guessing

**Decision:** The Java mapping extractor reads declarations only. An entity class carrying a persistence annotation with an explicit table name binds that class to that table; column and join annotations bind fields to columns with the declaring class carried as provenance. A repository interface extending a persistence repository type links to the entity its type argument names; derived query method names contribute candidate column mentions scored by exact field-name match, never by stemming. Dynamic queries, string-concatenated statements, and unresolved generics resolve to explicit unknown-table findings with the calling symbol preserved, following the existing unresolved doctrine.

```python
# src/inquest/code_intel/java/db_mapping.py (contract sketch)
from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.db_mapping import DbMappingFinding


class JavaDbMappingDocument(BaseModel):
    """One Java source file for mapping extraction."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class JavaDbMappingRequest(BaseModel):
    """Extract declared mappings over these documents."""

    model_config = ConfigDict(frozen=True)

    documents: list[JavaDbMappingDocument] = Field(default_factory=list)


class JavaDbMappingResult(BaseModel):
    """Findings plus explicit unknowns. Absence stays distinguishable."""

    model_config = ConfigDict(frozen=True)

    findings: list[DbMappingFinding] = Field(default_factory=list)
    unknown_tables: list[str] = Field(default_factory=list)
```

Covered with reasons: explicit table, schema, and catalog names on annotations; bare persistent fields as implicit columns resolved later by the naming chain; identifiers and join columns with association targets; join, secondary, and collection tables with both sides; inheritance strategies; named queries; mapper XML statements with namespace plus id; orm.xml and hbm.xml entity mappings; persistence units with mapping-file entries; changelog files naming tables. Skipped with reasons: annotation attributes that compute names at runtime; criteria-builder chains without literal field names; native queries built by concatenation across methods; custom naming-strategy classes, recorded by name.

**Alternative considered:** Full annotation semantic resolution through the type hierarchy. Rejected: it reintroduces the data-flow resolution the facts layer deliberately deferred, and review needs declared names, not inferred ones.

### D4: Python model and settings derivation without import execution

**Decision:** The Python mapping extractor reads source text only and never imports the checkout. A declarative model class with an explicit table name binds that class to that table; field assignments with column constructors bind attribute names to column names. A Django model with an explicit database table name binds identically; managers and raw cursor calls with literal SQL contribute embedded-SQL operations through the existing statement-structure rule. Engine construction URLs and settings database blocks contribute datasource kinds through the existing detector tables, extended with driver import signals. Migration directories contribute table mentions only.

```python
# src/inquest/code_intel/python/db_mapping.py (contract sketch)
from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.db_mapping import DbMappingFinding


class PythonDbMappingDocument(BaseModel):
    """One Python source file for mapping extraction."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class PythonDbMappingRequest(BaseModel):
    """Extract declared mappings over these documents."""

    model_config = ConfigDict(frozen=True)

    documents: list[PythonDbMappingDocument] = Field(default_factory=list)


class PythonDbMappingResult(BaseModel):
    """Findings plus explicit unknowns. Absence stays distinguishable."""

    model_config = ConfigDict(frozen=True)

    findings: list[DbMappingFinding] = Field(default_factory=list)
    unknown_tables: list[str] = Field(default_factory=list)
```

Covered with reasons: explicit table names on models; column constructor arguments; migration file table mentions; configuration URL and driver signals. Skipped with reasons: dynamically generated model classes; table names computed at runtime; environment-only settings with no checked-in default.

**Alternative considered:** Importing models to read runtime metadata. Rejected: executing checkout code at scan time breaks the read-only probe contract and introduces arbitrary-code execution into onboarding.

### D5: Scan proposes, the operator edits the prompt, the agent uses it next turn

The scan adds one database section: datasource kinds with keys, owned tables with provenance, candidate vocabulary terms, and explicit unknowns. It writes nothing. The operator copies what is right into the profile prompt: registry `owns` plus `datasources`, plus profile vocabulary terms. Once the profile moves to active, all in-progress investigations use it on the next read.

Example proposal from a checkout:

```json
{
  "repo_root": "billing-checkout",
  "datasource_kinds": ["postgresql"],
  "datasource_keys": ["spring.datasource.url"],
  "owned_tables": ["orders", "order_item"],
  "candidate_terms": ["order_id", "order_status"],
  "unknown_tables": ["audit_log"],
  "findings": [
    {"kind": "entity-table", "table": "orders", "symbol": "Order", "path": "model/Order.java", "line": 12}
  ]
}
```

Example approval — operator keeps `orders`, drops the noisy `audit_log` table, adds the alias the agent needs:

```json
{
  "owns": ["orders", "order_item"],
  "datasources": ["billing-db"],
  "vocabulary": [
    {"name": "order_id", "aliases": ["orderId"], "locations": [{"location_kind": "table_column", "ref": "orders.order_id"}]}
  ]
}
```

Unapproved proposals never steer routing, framing, or retrieval.

```python
# src/inquest/code_intel/db_mapping.py (contract sketch)
from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.db_mapping import DbMappingFinding


class DbTouchpointProposal(BaseModel):
    """Review-ready database section for one checkout. Advisory only."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Checkout anchor scanned.")
    datasource_kinds: tuple[str, ...] = Field(default=())
    datasource_keys: tuple[str, ...] = Field(default=())
    owned_tables: tuple[str, ...] = Field(default=())
    candidate_terms: tuple[str, ...] = Field(default=())
    unknown_tables: tuple[str, ...] = Field(default=())
    findings: tuple[DbMappingFinding, ...] = Field(default=())
```

**Alternative considered:** Auto-approving high-confidence mappings. Rejected: a misread annotation would steer every later investigation with no human record.

### D6: Secrets never leave the file, unknowns stay explicit

**Decision:** Redaction applies before any finding is constructed: secret-shaped keys mask values, connection strings contribute kind plus key only, and mapper or settings files contribute names only. Every extractor returns its unknowns separately from its findings, and the scan surfaces both. A checkout with no database touchpoints reports an explicit empty database section with zero counts, never an absent section, so reviewers distinguish scanned-clean from never-scanned.

**Alternative considered:** Best-effort value parsing for richer proposals. Rejected: it trades the one invariant reviewers rely on (nothing secret-bearing leaves the checkout) for proposal convenience.

### D7: Entity findings synthesize hubs; DDL wins every conflict

**Decision:** A binding step folds JPA/Hibernate findings into TableSchema hubs so DDL-less estates rank on the same footing as SQL-backed ones. The linker merges synthesized hubs under a DDL catalog with DDL winning every same-table conflict (same name with an empty or agreeing schema supersedes; anything else stays a separate hub). Linked-versus-unlinked is provenance, never admission: ranking iterates the merged catalog, and only template-SQL orphans with no mapping stay in `unlinked_tables` as explicit unknown with reason.

Naming follows the two-phase Hibernate contract. Implicit (logical) names resolve when the annotation is absent; physical naming always applies unless the identifier is quoted. Detection order is explicit `spring.jpa.hibernate.naming.*` / `hibernate.*` config, then the Spring Boot chain when the checkout smells like Spring, then the Hibernate defaults (JPA-compliant implicit, identity physical). The applied chain is recorded on the result; a bare `@Entity` without `@Table` resolves through it, `@Table(schema=...)` supplies the owning schema, and `@Table(catalog=...)` selects the datasource a hub binds to — hubs naming another catalog never enter this datasource. A custom strategy class resolves to the defaults plus an explicit unknown naming the class.

**Alternative considered:** Ranking operation-touched tables without hubs. Rejected: hub topology (fan-in, FK edges, link-table demotion) is what separates key tables from passing mentions; a flat operation list cannot carry it.

## Data Storage

No new tables in this design. The proposal is a transient value returned by the scan, logged by digest and counts, never banked. Approved state reuses existing rows: repository registry rows carry `owns` plus `datasources`; profile rows carry the approved vocabulary block; knowledge rows carry procedural facts with scan provenance where admitted. If proposal history ever needs banking, that is a new metadata table with its own decision entry, explicitly out of this design.

## Data Structures

Input and output schemas stay separate, never shared. `JavaDbMappingDocument` plus `JavaDbMappingRequest` plus `JavaDbMappingResult` live with the Java mapping module; `PythonDbMappingDocument` plus `PythonDbMappingRequest` plus `PythonDbMappingResult` live with the Python mapping module. `DbMappingFinding` plus `DbTouchpointProposal` live in the shared mapping module. `SUPPORTS` descriptors on both mapping modules extend the registry union with the mapping kinds they claim; the registry version digest moves with them. Reference kinds in intake stay unchanged; framework-declared names arrive as candidate vocabulary terms and grounded table names through the existing vocabulary path, never as new frame kinds.

## Interfaces

| Port | Method | Notes |
|---|---|---|
| Java mapping extractor | `extract(request) -> result` | Pure function over documents; bounded text; unknowns explicit |
| Python mapping extractor | `extract(request) -> result` | Pure function over documents; never imports the checkout |
| Capability registry | `build_registry()` | Gains the two mapping modules; snapshot golden pins the growth |
| Repo scan | `scan_repo_capabilities(root)` plus database section | Presence plus proposal; bounded walk discipline unchanged |
| Registry put | Existing repository put path | Approval writes `owns` plus `datasources`; no new shape |
| Profile put | Existing profile put path | Approval writes vocabulary terms; moving to active makes it live for all in-progress runs |

Builders land with services: the scan builder composes configuration, mapping, DDL, and facts modules in a fixed order. No routes, no CLI, no new outbound clients. Error responses are typed refusals at the scan boundary: unreadable roots refuse with a named error; oversized trees truncate with counts; corrupt descriptors fail the build, never the semantics.

## Implementation Detail

Assembly order: shared mapping values (`DbMappingFinding`, `DbTouchpointProposal`, closed kind vocabulary) → Java mapping extractor with golden fixtures → Python mapping extractor with golden fixtures → `SUPPORTS` additions plus registry snapshot update → scan database section aggregation → proposal rendering in the scan report → documentation tick.

```mermaid
graph TD
    C[Checkout files] --> J[Java mapping extractor]
    C --> P[Python mapping extractor]
    C --> R[Config plus DDL plus facts]
    J --> A[Database section aggregator]
    P --> A
    R --> A
    A --> S[Scan report with proposal]
    S --> H[Human review]
    H --> G[Registry owns plus datasources]
    H --> V[Profile vocabulary terms]
    G --> T[Routing grounding]
    V --> F[Framing grounding]
```

Each mapping function carries the port-boundary observability contract: one debug line at entry with document counts, one info or warning landmark at exit with finding counts plus unknown counts, and tracebacks on every except path. No payloads, no problem text, no checkout contents in messages: counts, digests, and bounded name lists only.

## Migrations

None. No tables, no chains touched.

## Testing Philosophy

Core prose: pin each framework signal with fixture checkouts carrying known declarations and assert finding kind, table, column, symbol, path, and line. Adversarial fixtures carry dynamic names, concatenated queries, and unresolved generics, asserting explicit unknowns rather than guessed tables. Contract prose: assert the mapping ports against scripted fakes plus the real extractors over the same fixtures. Replay prose: assert sorted-walk determinism with byte-equal proposals across runs. Durable prose: assert approval writes land on the registry and profile rows while unapproved proposals influence nothing. Edge prose: assert oversized trees truncate with counts and unreadable roots refuse with named errors. Golden prose: assert the registry snapshot pins the mapping-kind growth as a reviewable diff.

## Documentation Plan

`docs/design/db-static-identification.md`: this document. Audience is implementers and reviewers. It is the decision record for static database identification: framework coverage, closed vocabulary, extraction contracts, proposal shape, and test gates. It stays current through the build; any deviation lands here first.

`docs/design/repo-capability-registry.md`: gains a forward pointer to this document where the datasource detection section ends. Audience is implementers. One paragraph, no restructuring.

`docs/plans/recommendations.md`: the two database ledger entries move from open to implemented with gate counts at build. Audience is session continuity. No entry left without a status.

`tests/integration/README.md`: gains the fixture story for mapping goldens on adapter landing. Audience is developers. States what the live checkout proves and what stays scripted.

## Risks / Trade-offs

### Annotation dialect drift

**Risk:** A new persistence annotation or model base class arrives and the extractor silently misses it, so review sees a clean proposal over a database-touching checkout.

**Mitigation:** The registry snapshot golden fails loudly on any descriptor change and stays silent on code the descriptors do not claim; coverage verdicts keep reporting visible-unparsed database files, so the gap shows up as planning data rather than silent absence.

### Derived names misread as declared names

**Risk:** Repository derived query names or manager helpers suggest a column that no field declares, and the proposal binds the wrong table.

**Mitigation:** Derivation contributes candidates scored by exact field-name match only, with no stemming and no fuzzy fallback; below-threshold mentions stay hints, never findings.

### Proposal volume overwhelms review

**Risk:** A first scan over a large estate proposes thousands of touchpoints and the review queue the design depends on floods.

**Mitigation:** High-confidence explicit declarations sort first with dedup by natural key; batch approve and reject by scope is part of the review surface; nothing auto-applies regardless of volume.

### Redaction hides the mapping

**Risk:** Aggressive secret masking removes a key the extractor needs to name the datasource kind.

**Mitigation:** Redaction masks values only; kind detection reads schemes, driver classes, key names, and declaration shapes that never needed the value. Key-name signals still fire on redacted entries.

## Accessibility

No user-facing surface ships in this design. Proposal payloads, finding lists, and scan reports are machine-readable structures for operators and future surfaces; error strings stay descriptive without relying on color or layout. If a future surface renders mapping proposals, it inherits the platform accessibility obligations then, not here.
