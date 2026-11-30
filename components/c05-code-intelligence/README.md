# C05 — Code Intelligence

Kind-A pure library. Static code understanding only: no tenant I/O, no live
database reads, no network. Reads a repo checkout; emits symbols, facts,
ranked hits, graphs, and code-to-table links.

## Boundary contract

- **Owns:** parsing (tree-sitter grammars, symbol and scope extraction),
  the code model (symbols, call graphs, DB-operation refs), BM25 search
  with identifier-aware tokenization and deterministic ranking, deterministic
  fact resolvers (Java, Python), graph assembly plus sidecar ingestion,
  cross-repo traversal and hub ranking, static DDL catalog plus
  code-to-table links, and bounded repository completeness reporting.
- **Does-not-own:** evidence banking and qualification (C04), tenant grants
  (C11), runtime and log evidence (C06), live query execution of any kind.
- **Ships-as:** library. No routes, no persistence, no outbound clients.
- **Interfaces:** `interface.py` gains one port per build step
  (`CodeSearchPort`, `CodeFactsPort`, `CodeGraphPort`,
  `CodeTableLinkPort`, `CodeTraversalPort`, `CodeBranchPort`). Requests and results
  are never shared across ports.

## Physical mapping

Production code lives under `src/inquest/code_intel/` (navigation only;
this component owns it per the manifest's `core_package`). Generic pipeline
modules sit at that level; language specifics live in `java/` and `python/`
subdirectories, each with `grammar.py`, `symbols.py`, and `facts.py`
(`java/` also carries `branches.py` for branch-condition extraction).
This directory holds the contract surface: `README.md`, `manifest.py`,
`interface.py`, `config.py`, and `tests/`.

## Build order (narrow slice to completion)

```text
code model + natural declaration identity + line splitting (landed)
tree-sitter parsing (Java + Python grammars, symbol extraction, landed)
search port: tokenizer, BM25, deterministic ranking (landed)
deterministic fact resolvers (Java and Python landed)
graph assembly + sidecar ingestion (landed), table links (landed)
cross-repo traversal + hub ranking (landed)
```

Each build step gates on template conformance, pure-core unit tests, golden
fixtures under `tests/fixtures/`, and clean ruff, mypy strict, and pytest.
Single-file goldens (`sample.py`, `Sample.java`) pin edge details; the
`sample-python/` and `sample-java/` fixture projects prove whole-project
sweeps parse cleanly with golden symbol sets.

## Data Storage

No domain tables. Boundary caching rides the cache port keyed on
`(tenant_id, boundary, revision + query fingerprint)`; the revision pin is
the invalidation trigger. Golden fixtures are analyzer input and stay
lint-excluded.

Symbol references use repository scope, relative path, qualified name, kind, and
a textual declaration discriminator; implementation bodies and line spans are
not identity. Repository analysis reports complete, partial, or failed coverage,
including bounded XML, mapping, migration, and DDL limitations. DDL applies only
its supported CREATE TABLE and ALTER TABLE subset and reports unsupported
statements rather than claiming a complete migration engine. Schema-qualified
mapping names remain qualified through extraction.
