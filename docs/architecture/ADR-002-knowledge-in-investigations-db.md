# ADR-002 — Knowledge Sessions Live in the Investigations Database

Status: accepted. Date: 2026-11-02.

## Context

Knowledge placement was open: descriptors in the metadata database with per-run captures in the investigations database joined by fingerprint, versus a dedicated third store, versus per-tenant physical stores. Knowledge rows are tenant-specific and always read in the context of a run or a tenant session. The operating contract already fixes two databases with one Alembic chain each and no cross-DB joins.

## Decision

Keep two databases. Knowledge sessions, artifacts, and code-issue index rows live in the investigations database under tenant-scoped row-level security, alongside runs, evidence, hypotheses, findings, timeline, continuations, and jobs. No fingerprint join across databases. No third shared store. No physical database per tenant.

## Alternatives Rejected

Third shared logical knowledge database — rejected, adds a chain, cross-scope lifecycle, and join discipline for access patterns that are always run- or tenant-scoped.
Physical database per tenant — rejected, multiplies pool sizing, migration fan-out, and DSN resolution for isolation RLS already provides.
Split descriptors versus captures with fingerprint join — rejected, reintroduces the cross-DB join the data split forbids and splits one lifecycle across two chains.

## Consequences

The investigations Alembic chain owns knowledge tables. Every knowledge query carries a tenant predicate. Retention follows the run lifecycle. The metadata database keeps profiles, onboarding, and reference corpora only. The prior fingerprint-join proposal is retired.
