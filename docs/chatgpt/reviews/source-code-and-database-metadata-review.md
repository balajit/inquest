# Review: Source Code Analysis and Database Table Metadata

**Review date:** 2026-11-30  
**Review basis:** Current repository `main` branch, README/AGENTS contracts, C05/C06 implementation and tests  
**Status:** Findings and recommended direction; no application code changed by this review

## Executive summary

The main design correction is to stop using content hashes as the identity or invalidation mechanism for changing source code and database structure.

- A code symbol is a logical declaration in a file, not a hash of its current implementation.
- A database object is identified by its datasource/schema/name, not a hash of its current definition.
- A scan/revision timestamp and explicit refresh policy are sufficient for provenance and freshness.
- A complete scan can replace current state; a partial scan must preserve last-known-good state for objects it did not successfully inspect.

The existing code has useful foundations: Tree-sitter parsing, Java/Python-specific extractors, explicit unresolved findings, schema-qualified table identity, Oracle/PostgreSQL reflection, per-table grant checks, bounded operations, and a catalog snapshot. The work should simplify identity and refresh semantics while retaining these useful controls.

The current repository documentation explicitly mandates content keys and fingerprint-gated catalog snapshots. Those contracts must be revised alongside the implementation; changing only the Python functions would leave the architecture documents and component contracts contradictory.

## Operating assumptions

The owner has confirmed that the application is in development, has never run in production, and has no production clients whose behavior must be preserved. Therefore:

- Do not add compatibility layers solely to preserve experimental shapes.
- Existing tests that pin the old fingerprint behavior should be rewritten, not preserved as compatibility requirements.
- Simplify or consolidate migrations only after tracing the migration chain and confirming the development database can be recreated.
- Do not discard useful behavior such as grant enforcement, tenant scoping, bounded reflection, failure reporting, or safe partial-scan handling merely because fingerprinting is removed.

## Findings

### 1. Source symbol identity is tied to implementation content

**Evidence**

- `src/inquest/code_intel/model.py`: `SymbolRef` requires `content_key`; `content_key_for()` normalizes source bytes and computes SHA-256.
- `src/inquest/code_intel/symbols.py`: `_emit()` computes the key from the declaration span.
- `components/c05-code-intelligence/tests/test_c05_model.py` and `components/c05-code-intelligence/tests/test_c05_parse.py`: tests require deterministic content keys and content-sensitive identity.
- `components/c05-code-intelligence/README.md`: the build order explicitly says “code model + content keys”; its cache description also refers to a revision and query fingerprint.

**Gap**

An implementation-only edit changes the content key even when the logical method/class remains the same. The current `SymbolRef` also lacks the source file path, while `CodeSymbol` carries the path separately. Qualified names alone can collide across files and do not disambiguate overloaded methods.

**Recommendation**

Use a natural symbol reference based on repository identity, relative file path, qualified name, symbol kind, and a non-hashed declaration discriminator where required (for example, a method signature to distinguish overloads). Keep line spans as locations, not identity. Keep the checked-out revision as scan provenance, not as part of the cross-revision logical symbol identity. Do not hash the method body or entire source file to establish identity.

Do not invent a persistent source-symbol database: C05's component contract currently defines it as a pure library with no domain tables or persistence. First establish whether any existing consumer actually requires durable symbol storage.

### 2. Source analysis has multiple partially overlapping entry paths

**Evidence**

- `src/inquest/code_intel/parse.py` and `symbols.py` provide generic Tree-sitter parsing and symbol extraction for supported languages.
- `src/inquest/code_intel/pipeline.py` is a Java boundary extraction pipeline with a regex fallback; its result type is Java-specific.
- `src/inquest/code_intel/checkout_analysis.py` separately invokes Java and Python database-mapping extractors.
- `components/c05-code-intelligence/README.md` defines C05 as a pure static-analysis library.

**Gap**

There is no single repository-level result that makes file discovery, language parsing, symbol extraction, database touchpoint extraction, failures, skipped files, and completeness visible together. The current paths serve different purposes, but their boundaries and completeness semantics are not unified.

`analyze_checkout()` catches failures and can return empty values. `collect_xml_documents()` reads at most 32 XML files and skips files larger than 65,536 bytes, but those XML-specific skips are not represented as per-file outcomes in `CheckoutAnalysis`. A clean “no findings” result can therefore be difficult to distinguish from incomplete extraction.

**Recommendation**

Define one orchestration/result contract for a repository analysis run while retaining language-specific implementations behind a common seam. Record per-file outcomes and stage-level failures. Make truncation/limits explicit. Do not silently interpret a failed stage as a successful empty analysis.

### 3. Database touchpoint extraction is line/regex-oriented and loses schema qualification

**Evidence**

- `src/inquest/code_intel/java/db_mapping.py` documents line scans and uses regular expressions for declarations and SQL calls.
- `src/inquest/code_intel/python/db_mapping.py` documents indent-aware line scans and uses regular expressions.
- Both modules implement `_table_of()` by taking the final dotted segment, discarding a schema/catalog prefix.
- `src/inquest/code_intel/checkout_analysis.py` combines the Java and Python mapping outputs.

**Gap**

Dynamic SQL, multiline statements, helper-built queries, and framework-specific query APIs are difficult to resolve reliably. Reducing a qualified table to its last segment can conflate same-named tables in different schemas.

**Recommendation**

Use structural parsing and framework-aware extractors where practical. Preserve schema/catalog qualification through extraction and linking. Keep explicit `RESOLVED`, `PARTIAL`, and `UNRESOLVED` outcomes; do not guess a table when the source is dynamic or insufficient.

### 4. Static DDL analysis is intentionally incomplete and does not model migration history

**Evidence**

- `src/inquest/code_intel/tables.py` documents support for `CREATE TABLE`, selected `ALTER TABLE` operations, keys, and foreign keys.
- The same module explicitly skips indexes, checks, triggers, and views.
- Its documented merge rule is first-definition/column-first-wins; it says the catalog describes shape, not migration order.
- C05 fixtures include SQL and Python migration examples.

**Gap**

The parser can produce a useful table shape, but it does not represent a comprehensive database catalog or the effective schema after an ordered migration sequence. Treating independent migration declarations as if they were the final schema can miss later column additions, renames, drops, and constraint changes.

**Recommendation**

Keep the existing parser as a bounded static DDL extractor, but add ordered migration interpretation only where migration formats can be supported deterministically. Otherwise report the limitation rather than claiming an effective schema. Expand metadata coverage in a staged way: indexes, unique/check constraints, defaults, generated/identity attributes, comments, views/materialized views, and partitions where supported.

### 5. Database structure fingerprinting is a cache invalidation dependency

**Evidence**

- `src/inquest/runtime/db.py`: `StoredCatalog.fingerprint`, `fingerprint_tables()`, and the `capture()` comparison at the current-state snapshot decision.
- `src/inquest/foundation/persistence/migrations/investigations/versions/0002_datasource_universe.py`: the initial snapshot table has a non-null `fingerprint` column; migration 0004 renames the table.
- `src/inquest/runtime/persistence/repositories.py`: catalog repository maps the fingerprint to and from the snapshot row.
- `components/c06-runtime/interface.py`: re-exports `fingerprint_tables`.
- `components/c06-runtime/README.md`, `docs/design/datasource-analyzer.md`, `docs/architecture/ADR-006-datasource-analyzer-graph.md`, and `docs/plans/datasource-analyzer-plan.md` describe or depend on structure fingerprint behavior.

**Gap**

A changing schema is expected. A cryptographic structure fingerprint is not needed to decide whether to refresh a development-stage catalog. It adds a second definition of freshness alongside `checked_at`, `max_age_s`, and `force_refresh`.

**Recommendation**

Use explicit refresh policy: force refresh or a configured maximum age. Reflect current metadata, upsert by natural object identity, and update `checked_at`/`reflected_at`. Remove the structure fingerprint from the catalog snapshot and its migration/model/repository/port surface.

Preserve the existing important rules:
- Scoped allowlist captures must not overwrite the full datasource snapshot.
- A partial or failed scan must not delete objects it failed to inspect.
- A complete successful scan may replace current membership and mark objects no longer present as removed/inactive.
- Per-object grant checks, typed failures, bounded operations, and last-known-good values remain explicit.

### 6. A second catalog fingerprint affects diagnostic template reuse

**Evidence**

- `src/inquest/runtime/diagnostics.py`: `catalog_fingerprint()` delegates to `fingerprint_tables()`.
- `src/inquest/runtime/querybank.py`: saved queries carry a `catalog_hash`.
- `components/c06-runtime/interface.py` exports `catalog_fingerprint`.

**Gap**

Removing `fingerprint_tables()` alone will break the diagnostic query-bank dependency. A whole-catalog hash is not a suitable long-term validity test when schema metadata is expected to change.

**Recommendation**

Trace every query-bank writer and reader. Replace whole-catalog fingerprint matching with direct revalidation of each saved template's referenced datasource/schema/table/column set against the current catalog and current grants. Keep `template_hash()` only if it is used as the identity of the planned SQL template itself; it is not a database-structure fingerprint and should not be removed by accident.

### 7. The metadata model needs broader coverage and stronger qualified references

**Evidence**

- `src/inquest/code_intel/model.py`: `TableRef` has datasource/schema/table; `ColumnSchema` has name/type/nullability; `ForeignKeyRef.ref_table` is a string.
- `src/inquest/runtime/db.py`: reflected table models include more runtime-specific signals, but the shared `TableSchema` remains a smaller structural shape.
- `src/inquest/code_intel/tables.py` documents omitted metadata classes.

**Gap**

The shared schema model does not yet cover enough database metadata for a full catalog, and a string-only foreign-key target makes schema-qualified relationships less explicit.

**Recommendation**

Use one canonical metadata vocabulary for datasource/schema/table/column and a structured qualified reference for foreign-key targets. Add metadata fields and object types incrementally, with explicit dialect capability/unsupported states. Do not automatically turn the current one-row snapshot into many persistence tables: C06 currently owns one snapshot table, and the design should preserve that boundary unless a demonstrated access pattern requires normalization.

### 8. Scan completeness and refresh lifecycle need one explicit contract

**Evidence**

- C05 has `ParseOutcome`, `CorpusExtraction`, and `CheckoutAnalysis`, but completeness information is distributed.
- C06 has `DatabaseCatalogResult.truncated`, per-object outcomes, failures, and timestamps, but no single consistent scan summary shared with source analysis.
- `src/inquest/runtime/db.py` contains snapshot freshness, merge, failure-only retry, count refresh, and signal-folding paths.

**Recommendation**

Define scan-level status, start/end timestamps, discovered/analyzed/skipped/failed counts, and limitations. Preserve per-file/per-object outcomes. Make deletion/reconciliation contingent on a complete scan. Use timestamps and explicit refresh policy rather than content hashes.

## Fingerprint scope: remove narrowly and deliberately

Remove fingerprints whose purpose is source-symbol content identity or database-catalog structure identity:

- `content_key_for()` and `SymbolRef.content_key`.
- `fingerprint_tables()` and `StoredCatalog.fingerprint`.
- The database snapshot fingerprint column and its read/write mapping.
- `catalog_fingerprint()` and the whole-catalog hash dependency in query-bank reuse.

Do not mechanically remove every SHA-256/digest in the repository. Trace separately:
- `template_hash()` identifies a SQL template shape.
- `config_fingerprint()` supports redacted configuration capture and secret-rotation diffs.
- `inventory_digest` / `registry_digest` summarize repository-registry projections. Determine whether they are merely source-inventory change detectors; if so, replace them with scan/revision/timestamp semantics. If they serve a separate contract, document that contract before retaining them.

A Git revision/commit identifier may remain as provenance for the exact checkout analyzed. It must not be mistaken for a content fingerprint used as a logical symbol ID.

## Priority

| Priority | Work |
|---|---|
| P0 | Remove source content-key identity and database catalog fingerprint invalidation, including all consumers and tests |
| P0 | Replace diagnostic catalog-hash reuse with direct dependency revalidation |
| P1 | Define natural symbol/table/column identities and preserve schema qualification |
| P1 | Unify scan completeness and partial-scan safety |
| P1 | Improve Java/Python mapping extraction and preserve unresolved states |
| P1 | Add ordered migration interpretation or explicit limitations |
| P2 | Expand static/live metadata coverage and dialect capability reporting |
| P2 | Simplify or consolidate development migrations after confirming database reset assumptions |

## Boundaries to preserve

- C05 remains a pure static-analysis library unless an actual consumer demonstrates a persistence requirement.
- C06 remains the owner of live database reflection and the current snapshot persistence seam.
- No cross-database joins; keep the existing metadata/investigations split.
- Keep tenant scoping, grants, bounded work, typed errors, and function-complete observability.
- No production compatibility shim is required, but no destructive database reset should be assumed without checking the operator's development-data expectations.
