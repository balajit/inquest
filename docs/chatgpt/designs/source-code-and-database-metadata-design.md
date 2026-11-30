# Design: Source Code Identity and Database Metadata Refresh

**Status:** Proposed  
**Date:** 2026-11-30  
**Related review:** `docs/chatgpt/reviews/source-code-and-database-metadata-review.md`

## 1. Design objective

Make source and database metadata easy to refresh because both are expected to change throughout development.

The design uses:
- Natural logical identity for source symbols and database objects.
- Scan IDs, revisions, and timestamps for provenance.
- Explicit TTL/force-refresh policy for database snapshots.
- Complete-scan replacement and partial-scan preservation rules.
- Direct validation of the dependencies a consumer actually uses.

It does not use cryptographic fingerprints of source spans or database catalog structure as identity or freshness triggers.

## 2. Decisions

### D1 — A source symbol is identified by its declaration, not its body

Recommended logical symbol key:

```text
(repository_id, relative_path, qualified_name, symbol_kind, declaration_discriminator)
```

`declaration_discriminator` is empty when the other fields are unique. It may contain a normalized signature or parameter/type discriminator to distinguish overloaded methods or duplicate declarations. It must not contain a hash of the implementation body.

`start_line` and `end_line` are mutable locations, not identity.

The analyzed revision belongs to the analysis-run provenance:

```text
SourceAnalysisRun
  scan_id
  repository_id
  source_revision
  started_at
  completed_at
  status
  file_counts
  limitations
```

`RevisionScope.revision` can remain as the exact checkout/revision reference used by a parse invocation. It should not make a logical symbol a different entity on every commit.

C05 currently has no domain persistence. The design does not introduce source-symbol tables or durable symbol IDs unless a caller/consumer trace proves that persistence is required.

### D2 — A database object is identified by its natural qualified name

Recommended keys:

```text
Datasource: (tenant_id, datasource_id)
Schema:     (datasource_id, schema_name)
Table:      (datasource_id, schema_name, table_name)
Column:     (datasource_id, schema_name, table_name, column_name)
Index:      (datasource_id, schema_name, table_name, index_name)
Constraint: (datasource_id, schema_name, table_name, constraint_name)
```

Use case-folding/identifier normalization only according to the existing dialect and quoted-identifier rules. Do not discard schema qualification. Foreign-key targets should be structured qualified references rather than a bare string where possible.

### D3 — Current metadata is refreshed explicitly

A database catalog refresh is requested when:
- `force_refresh` is true; or
- the stored `checked_at` is older than the configured `max_age_s`; or
- no snapshot exists.

The refresh decision does not compare catalog hashes.

On refresh:
1. Discover the objects in the requested scope.
2. Reflect supported metadata through the dialect adapter.
3. Normalize the result into the shared metadata model.
4. Upsert by natural identity.
5. Update `reflected_at` and `checked_at`.
6. Record completeness and per-object failures.

A snapshot may still be served within its TTL. This is a deliberate time-based cache, not a content-triggered cache.

### D4 — Complete and partial scans have different reconciliation semantics

A scan result must distinguish at least:
- `COMPLETE`: all intended objects were inspected successfully.
- `PARTIAL`: some objects/files were skipped, timed out, refused, or failed.
- `FAILED`: the scan could not produce a trustworthy result.
- `TRUNCATED`: configured ceilings prevented full coverage (may be represented as a limitation attached to PARTIAL).

Rules:
- A complete full-scope scan may replace the prior current-state inventory. Objects absent from that successful scan can be marked inactive/removed.
- A partial full-scope scan must not delete objects that were not successfully inspected. Preserve last-known-good metadata for those objects and attach the failure/limitation.
- A scoped/allowlist scan must not overwrite the full-datasource snapshot. Keep the existing scoped-capture isolation rule.
- A failure-only retry updates the requested objects; it does not silently declare the rest of the datasource absent.
- Authorization death remains fail-closed. Per-object failures remain visible.

### D5 — Source analysis has the same completeness discipline

One repository analysis orchestration result should summarize:
- discovered files;
- supported and unsupported languages;
- analyzed, skipped, oversized, and failed files;
- parser errors and recovered symbols;
- extracted database mappings;
- unresolved/partial mappings;
- XML/migration scan limits;
- stage-level failures.

Language-specific parsers/extractors remain behind C05-owned seams. A failed extraction stage must not be represented as a successful empty result.

### D6 — Static declarations and live metadata remain separate evidence sources

Static source/DDL analysis describes what the code and migration files declare. Live reflection describes what exists in a particular datasource at a particular time.

Do not merge these into one unqualified truth. Reconciliation should report:
- declared and observed;
- declared but not observed;
- observed but not declared;
- conflicting definitions;
- unresolved or incomplete evidence.

The live database is authoritative for observed runtime structure. Source/DDL is authoritative for declared intent. Both carry provenance and observation time.

### D7 — Query-bank reuse validates only what the template depends on

Remove the whole-catalog hash as a reuse condition.

A saved diagnostic template should retain its declared dependency set (datasource, schema, table, columns, operation, dialect). Before execution:
1. Resolve each referenced object against the current catalog.
2. Confirm required columns and types/constraints used by the plan still exist.
3. Recheck current grants.
4. Re-plan or reject with a typed, explainable reason when dependencies no longer resolve.

`template_hash()` may remain as an identity for the generated SQL template itself. It is not a substitute for schema validation.

### D8 — Keep useful digests outside this change's scope unless traced

Do not mechanically delete every digest in the repository.

- `content_key_for()` is a source-body fingerprint and is in scope for removal.
- `fingerprint_tables()` / `catalog_fingerprint()` are database-structure fingerprints and are in scope for removal.
- `template_hash()` identifies a planned template and is not automatically in scope.
- `config_fingerprint()` protects redacted configuration capture/diff semantics and is not automatically in scope.
- Repository registry `inventory_digest` / `registry_digest` must be traced. Remove or replace them if they exist only to detect changing source-derived inventory; otherwise document their separate contract.

## 3. Canonical metadata shapes

These are logical shapes, not an instruction to create one SQL table per entity.

### Source analysis

```text
SourceAnalysisRun
  scan_id
  repository_id
  source_revision
  started_at
  completed_at
  status
  files_discovered
  files_analyzed
  files_skipped
  files_failed
  limitations[]

SourceFileAnalysis
  repository_id
  relative_path
  language
  status
  analyzed_at
  symbols[]
  findings[]
  limitations[]

SymbolRef
  repository_id
  relative_path
  qualified_name
  symbol_kind
  declaration_discriminator

CodeSymbol
  ref
  name
  kind
  start_line
  end_line

CodeRelationship
  source_symbol_ref
  target_symbol_ref
  relationship_type
  confidence
```

C05 remains a pure library. These are output contracts unless an existing consumer requires durable persistence.

### Database catalog

```text
DatabaseCatalogSnapshot
  tenant_id
  datasource_id
  dialect
  tables[]
  reflected_at
  checked_at
  scan_status
  limitations[]
  outcomes[]
  counts/signals (only where currently consumed)

TableRef
  datasource_id
  schema_name
  table_name

ColumnSchema
  name
  data_type
  nullable
  ordinal_position
  default_value
  precision
  scale
  identity/generated attributes
  comment

ForeignKeyRef
  local_columns[]
  referenced_table: TableRef
  referenced_columns[]
  constraint_name
```

Add indexes, unique/check constraints, views, materialized views, synonyms, partitions, and comments in stages, with dialect capability declarations. Do not claim an object type is absent when the adapter cannot inspect it.

C06's existing one-row-per-(tenant, datasource) snapshot is the default persistence shape. Normalize into additional database tables only if measured consumers/access patterns justify it.

## 4. Refresh state machine

```mermaid
stateDiagram-v2
    [*] --> NoSnapshot
    NoSnapshot --> Scanning: capture
    FreshSnapshot --> FreshSnapshot: within TTL / no force
    FreshSnapshot --> Scanning: expired or force refresh
    Scanning --> Complete: all requested scope inspected
    Scanning --> Partial: some objects failed or were skipped
    Scanning --> Failed: no trustworthy result
    Complete --> CurrentSnapshot: replace current full-scope state
    Partial --> CurrentSnapshot: merge last-known-good + explicit outcomes
    Failed --> CurrentSnapshot: retain prior state, record failed attempt
    CurrentSnapshot --> FreshSnapshot
```

The state machine is descriptive. The implementation should use the repository's existing typed models and ports rather than introducing an unneeded workflow framework.

## 5. Explicit non-goals

- No source-file or symbol-body cryptographic hashes.
- No database catalog structural fingerprint.
- No hash mismatch as an admission/refusal condition.
- No cross-database joins.
- No C05-owned persistence without a demonstrated consumer requirement.
- No automatic schema guessing for dynamic SQL.
- No removal of grant checks, tenant scoping, bounded operations, typed failures, or useful row-count/activity signals.
- No broad deletion of unrelated configuration/template digests.

## 6. Acceptance criteria

1. Editing a method body without renaming/moving the declaration leaves its logical symbol reference unchanged.
2. Moving a method to another file changes the path-based reference unless an explicit rename/move relation is recorded.
3. Overloaded methods are distinguishable without hashing their bodies.
4. A database column datatype change updates the same logical column identity.
5. No catalog hash is required to refresh a datasource snapshot.
6. TTL and force-refresh behavior are deterministic and tested.
7. A complete full scan reconciles removals; a partial scan never deletes uninspected objects.
8. A scoped capture cannot overwrite the full catalog snapshot.
9. Query-bank reuse revalidates referenced objects and grants without comparing a whole-catalog fingerprint.
10. Static and live metadata remain separately attributable and can be reconciled.
11. C05 remains persistence-free unless a traced consumer requirement changes that boundary.
12. Tests, component READMEs, ADRs, migration docs, and exports no longer claim that source-content or catalog fingerprints are required.
