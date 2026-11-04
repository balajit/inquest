# ADR-005 — SQLAlchemy Core Generates Diagnostic SQL; sqlglot Reserved for String Intake

Status: accepted. Date: 2026-11-03.

## Context

The diagnostic query planner must turn a slim `DiagnosticQuestion` (tenant, datasource, query terms, touchpoint refs, budgets) into read-only SQL executed verbatim through MCP servers that accept raw strings only. Two candidate libraries: SQLAlchemy Core (object-based SQL construction, already in the tree) and sqlglot (SQL parsing and transpilation).

## Decision

SQLAlchemy Core generates all diagnostic SQL from catalog objects. The planner builds a `sa.Select` from the `PlannedQuery` structure plus allowlisted `TableSchema` rows; identifiers enter only from the catalog, quoting and escaping happen by construction, and no hand-written SQL exists in the hot path. `build_template` compiles with `literal_binds=False` for deterministic `?`-only bank text; `build_final` compiles per target dialect (Postgres `LIMIT`, Oracle `FETCH FIRST`) with `literal_binds=True` for the MCP boundary. sqlglot is reserved for a future string-intake path and is not a dependency today.

## Alternatives Rejected

Generating SQL strings then parsing or transpiling them with sqlglot — rejected, builds a string only to parse it back, creating the injection surface the design avoids while adding a step and a dependency for no gain.
A full-grammar validator over generated SQL — rejected, unnecessary power: generated SQL needs only the purpose-built guardrail (single statement, read verb, forbidden and locking keywords refused) plus catalog-membership and per-table grant checks, and parsing is never a substitute for authorization.

## Consequences

Generation stays in `src/inquest/runtime/diagnostics.py` with per-dialect compile tests in `test_c06_diagnostics.py`. Banked templates carry their dialect in the hash, so no transpilation is owed. If model-proposed or operator-supplied SQL strings are ever accepted, sqlglot becomes the intake parser (parse, extract tables, normalize, re-emit, then run the same grant checks) under a new decision, not a silent import.
