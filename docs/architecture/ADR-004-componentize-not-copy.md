# ADR-004 — Componentize, Never Lift-and-Shift

Status: accepted. Date: 2026-11-02. Standing instruction for the whole rebuild.

## Context

A predecessor implementation exists with useful logic but compromised shells: oversized bootstrap, oversized dependency wiring, oversized ORM, and test doubles kept inside production sources. Copying files as-is would carry those scars into the new component layout and defeat the template, port, and test discipline.

## Decision

No predecessor file moves as-is. Every extraction rebuilds to the component template with a per-component adopt, adapt, or defer verdict recorded before work starts. Logic may be adopted or adapted; shells are always rewritten to `manifest.py`, `interface.py`, `config.py`, `core/`, `persistence/`, and `tests/`. Ports are `runtime_checkable` protocols with frozen envelopes that are never shared between directions. Test doubles live in `tests/doubles/` and are never importable from `src/`.

## Alternatives Rejected

Lift-and-shift file moves — rejected, preserves god modules and layering inversions.
Bulk adopt verdicts without per-component review — rejected, the architect role refuses bulk verdicts; each component earns its verdict one at a time.

## Consequences

File counts reconcile by responsibility, not by path: the inventory proves coverage while shapes change. Tests are rewritten to the template (pure-core unit, port contract with real plus fake, golden and replay where behavior pins). Any drift from the template fails review regardless of logic fidelity.
