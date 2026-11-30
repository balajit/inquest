# Luna implementation prompt: Source Code and Database Metadata Refactor

You are implementing the approved source-code-analysis and database-metadata simplification described in:

- `docs/chatgpt/reviews/source-code-and-database-metadata-review.md`
- `docs/chatgpt/designs/source-code-and-database-metadata-design.md`

The owner has confirmed that the application is in development, has never run in production, and has no production clients. Do not preserve experimental shapes or behavior solely for backward compatibility. Prefer the simplest correct design.

## Objective

Remove cryptographic fingerprints used as source-symbol identity or database-catalog identity/freshness triggers. Replace them with natural logical identities, scan provenance, timestamps, explicit refresh policy, direct dependency validation, and safe complete/partial scan semantics.

Do not interpret this as permission to delete every hash/digest in the codebase. Trace each digest and remove only those within the agreed scope.

## Mandatory repository contract

Read `AGENTS.md`, `README.md`, `docs/architecture/README.md`, `docs/plans/README.md`, and the two ChatGPT review/design documents before editing.

Follow the repository operating contract:
- Exhaust the codebase before changing a seam.
- For every changed seam, identify all callers, readers, writers, tests, migration(s), and test doubles.
- Trace the path end-to-end and distinguish observed facts from inference.
- Use frozen Pydantic envelopes and Protocol ports; no ad-hoc dicts across ports.
- Preserve tenant isolation, grant enforcement, bounded operations, typed failures, and function-complete observability.
- Run `ruff`, strict `mypy` on touched code, unit tests, and the relevant integration suite.
- Do not deploy, publish, create issues/PRs, or commit/push. Leave changes uncommitted for review.
- Do not write operator-specific identifiers, real datasource names, credentials, hostnames, schemas, or paths into source, tests, fixtures, or docs. Use synthetic fixture values only.
- Do not use environment flags to support old and new models simultaneously. No dual-schema readers or compatibility shims.

## Step 1 — Exhaustive impact trace before editing

Search the full repository for these symbols/fields and every indirect serialization/storage reference:

### Source symbol identity
- `content_key_for`
- `content_key`
- `SymbolRef`
- `RevisionScope`
- `CodeSymbol`
- `extract_symbols`
- `parse_source`
- any cache key built from source revision/query fingerprints
- graph/sidecar serialization of symbol references
- repository registry `inventory_digest`, `registry_digest`, and `source_revision`

### Database catalog identity/freshness
- `fingerprint_tables`
- `StoredCatalog.fingerprint`
- `catalog_fingerprint`
- `catalog_hash`
- `max_age_s`
- `force_refresh`
- `checked_at`
- `reflected_at`
- `CatalogSnapshotRepository`
- `DbCatalogStore`
- all snapshot model/ORM/migration fields and JSON serialization
- C06 interface exports and consumer imports

### Diagnostic query bank
- `template_hash`
- saved query writers/readers
- dependency table/column sets
- `revalidate`
- grant checks at execution time

### Source and DDL analysis
- `extract_corpus`
- `extract_java_boundary`
- `extract_java_mappings`
- `extract_python_mappings`
- `analyze_checkout`
- `collect_xml_documents`
- `parse_ddl`
- `_parse_create`
- `_parse_alter`
- all Java/Python/SQL/XML fixtures and their golden tests

For each changed seam, record in your working notes:
1. callers;
2. readers;
3. writers;
4. tests;
5. migration(s);
6. test doubles;
7. end-to-end request/response path;
8. any unknown link.

Do not begin code changes until this inventory is complete. If a required path cannot be established from evidence, report the gap rather than guessing.

## Step 2 — Resolve digest scope precisely

Remove these source/database structure mechanisms:

1. `content_key_for()` and `SymbolRef.content_key`.
2. `fingerprint_tables()` and `StoredCatalog.fingerprint`.
3. The catalog snapshot fingerprint column and all repository/store/interface mappings for it.
4. `catalog_fingerprint()` and whole-catalog hash matching in diagnostic query-bank reuse.

Audit `inventory_digest` and `registry_digest`: if they exist solely to detect changes to source-derived repository inventory, replace that behavior with scan/revision/timestamp provenance and update every reader/writer/test/migration. If they serve a separate explicit registry contract, retain only after documenting the contract and proving it is not being used as a source-code fingerprint.

Do not remove `template_hash()` merely because it uses SHA-256: it identifies a planned SQL template, not the database structure. Keep `config_fingerprint()` unless a separate owner decision changes the redacted configuration-capture and secret-rotation semantics. Keep Git revision/commit identifiers as provenance for the checkout; do not use them as symbol logical identity.

## Step 3 — Implement logical source symbol identity

Replace content-based identity with a natural key that is stable across implementation edits:

```text
(repository_id or repo_ref, relative_path, qualified_name, symbol_kind,
 declaration_discriminator)
```

Use the actual repository model and current C05 contracts; do not introduce a new repository ID model by assumption. The discriminator must distinguish overloaded declarations (for example, a normalized method signature) without hashing method bodies.

Requirements:
- `SymbolRef` must carry enough information to distinguish same-named symbols in different files.
- `CodeSymbol` line spans remain descriptive locations, not identity.
- `RevisionScope.revision` remains available as exact scan/checkout provenance, but should not make a logical symbol different on every commit.
- Update Java/Python symbol visitors, graph/sidecar serializers, exports, and all tests.
- Test that a body-only edit leaves the logical reference unchanged.
- Test that overloads are distinguishable.
- Test path moves and qualified-name changes explicitly; do not silently pretend a rename is the same identity.
- Do not create source symbol persistence tables. C05 is specified as a pure library with no domain persistence. Revisit only if the exhaustive caller trace proves a durable storage requirement.

## Step 4 — Unify source analysis completeness without flattening language boundaries

Keep Java and Python implementations language-specific behind C05-owned interfaces. Provide a coherent repository-level analysis result that exposes:
- discovered/analyzed/skipped/failed file counts;
- per-file language and outcome;
- parse errors and recoverable symbols;
- DB mapping findings with resolved/partial/unresolved confidence;
- XML and migration scan limits;
- stage-level failure details;
- an explicit complete/partial/failed status.

Fix silent or under-reported skips in bounded XML collection. If a cap is hit or a file is too large, report the affected count/path and limitation. Do not convert failed extraction into an ordinary empty result.

Do not blindly route all Java/Python DB mapping through Tree-sitter if a framework-specific extractor is more reliable. Instead, define a common result contract and choose AST/framework-aware parsing where it improves correctness.

Preserve schema/catalog qualification end-to-end. Remove `_table_of()` behavior that discards the schema from qualified names. Keep unresolved dynamic SQL explicit; do not guess.

## Step 5 — Improve static DDL and migration semantics

Retain the current supported DDL behavior while making its limitations explicit. Decide, based on actual fixture and migration formats, which migration operations can be applied deterministically.

At minimum:
- preserve schema-qualified table identities;
- apply ordered CREATE/ALTER operations when supported;
- handle column additions and supported constraints in migration order;
- report unsupported operations and incomplete migrations;
- do not treat first-definition-wins as the final effective schema when later migrations modify it;
- expand indexes, unique/check constraints, defaults, generated/identity columns, comments, views/materialized views, and partitions only with dialect/source evidence and tests.

Do not invent a complete SQL migration engine. A bounded supported subset plus explicit unresolved operations is preferable to false certainty.

## Step 6 — Remove database catalog fingerprinting and replace its behavior

Implement timestamp/TTL refresh policy:
- refresh if no snapshot exists;
- refresh if `force_refresh` is true;
- refresh if `checked_at` exceeds configured `max_age_s`;
- otherwise serve the current snapshot.

On refresh, upsert metadata by natural identity:
- datasource;
- schema;
- table;
- column;
- constraint/index/relationship as supported.

Preserve the current C06 one-snapshot-row-per-(tenant, datasource) persistence boundary unless the impact trace proves a concrete consumer/access-pattern reason to normalize it.

Keep the following behaviors unless the trace proves they are redundant:
- tenant scoping and RLS;
- per-table grant checks;
- bounded reflection/timeouts/budgets;
- typed failure taxonomy;
- per-object failure ledger;
- counts/velocity/freshness signals and their consumers;
- scoped allowlist capture isolation;
- last-known-good metadata for failed objects.

Reconciliation rules:
- complete full-scope scan: replace current membership and mark/remove objects no longer present;
- partial full-scope scan: preserve prior metadata for objects not successfully inspected, attach outcomes, and do not mark them absent;
- scoped scan: never overwrite the full-scope snapshot;
- failed scan: retain the previous snapshot and record the failed attempt.

The absence of a fingerprint must not cause stale snapshots to be served indefinitely. TTL and force-refresh must be explicit and tested.

## Step 7 — Replace query-bank catalog fingerprint checks

Trace every `catalog_hash` writer/reader and `revalidate()` call.

A saved query/template should retain the exact dependency set it uses. Before reuse/execution:
- resolve each referenced datasource/schema/table/column against the current catalog;
- validate the fields needed by the query plan;
- recheck current grants;
- re-plan or fail with a typed, explainable reason if a dependency is missing or incompatible.

Do not use a whole-catalog hash. A change to an unrelated table must not invalidate a template that does not depend on that table. A change to a referenced column must be detected by direct validation.

Keep the SQL template's own identity hash if it has a separate purpose.

## Step 8 — Metadata model and dialect capabilities

Expand the shared metadata contract only with evidence-backed fields and tests. Consider:
- column ordinal position, precision/scale, default, identity/generated flags, comments;
- structured foreign-key target reference including schema;
- unique/check constraints;
- indexes;
- views/materialized views;
- synonyms;
- partition metadata.

Define per-dialect capability reporting. “Unsupported/unavailable” must not be conflated with “not present.” Keep Oracle and PostgreSQL specifics behind their existing adapter seams.

Do not turn the catalog into a normalized persistence schema by default. Keep the current snapshot boundary unless proven otherwise.

## Step 9 — Update documentation and migration strategy

Update all now-contradictory docs, including as applicable:
- `components/c05-code-intelligence/README.md`
- `components/c06-runtime/README.md`
- `docs/design/datasource-analyzer.md`
- `docs/architecture/ADR-006-datasource-analyzer-graph.md`
- `docs/plans/datasource-analyzer-plan.md`
- relevant requirements and integration suite manifests.

Record the decision and rejected alternatives in an ADR if the existing ADR-006 must be superseded or amended.

Migrations:
- Trace both investigations and metadata Alembic chains.
- Since the application has no production clients, prefer one clean schema/migration story over compatibility shims.
- Do not silently assume operator development data is disposable. State whether the plan is a clean reset/re-baseline or a forward migration, and request owner approval before destructive database changes.
- Do not create dual-schema readers.

## Step 10 — Test strategy and gates

Update tests rather than retaining assertions for old content-key/fingerprint behavior.

Required tests:
- symbol identity stable across body edits;
- symbol identity distinguishes overloads and files;
- path/name changes have explicit semantics;
- source analysis reports skipped/failed/truncated files;
- schema-qualified DB touchpoints survive extraction;
- dynamic SQL remains unresolved rather than guessed;
- ordered DDL operations produce the supported effective shape;
- table/column identity stable across metadata changes;
- TTL and force-refresh work without fingerprints;
- full successful scans reconcile removals;
- partial/failed scans preserve last-known-good objects;
- allowlist scans do not overwrite full snapshots;
- query-bank templates survive unrelated catalog changes but reject missing/changed dependencies;
- grant checks still run at execution time;
- tenant isolation, bounded work, and typed failure behavior remain intact.

Run:
```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
uv run pytest -q
uv run pytest tests/integration -q
```

Run focused C05/C06 component tests during development. Integration tests that need live services may skip when unavailable; compare against baseline and investigate new skips. Do not weaken assertions to make tests pass.

## Deliverables

1. Implemented code and tests for the agreed identity/refresh changes.
2. Updated C05/C06 contracts and relevant architecture/design/plan docs.
3. A concise impact-trace summary listing callers/readers/writers/tests/migrations/doubles for every changed seam.
4. A concise test report with exact commands and outcomes.
5. A list of remaining limitations and any owner decision still required.

Do not commit or push. Leave the working tree ready for review.
