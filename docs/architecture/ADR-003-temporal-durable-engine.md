# ADR-003 — Temporal Stays the Durable Engine

Status: accepted. Date: 2026-11-02.

## Context

Durability for investigation lifecycles, continuations, replay, retries, and multi-day survival needs an execution guarantee beyond a reasoning-graph checkpointer. The operating contract already places Temporal activities in C01 calling other components through ports.

## Decision

Temporal remains the durable engine for C01 orchestration. Any graph-based reasoning construct lives inside C02 as the reasoning implementation detail and is invoked through Temporal activities via ports. Checkpoint state is never a substitute for durable execution history.

## Alternatives Rejected

Replacing Temporal with a graph checkpointer for orchestration — rejected, trades execution guarantees (replay, exactly-once activity semantics, crash survival) for step persistence.
Running two durable engines side by side — rejected, doubles operational surface and replay semantics with no phase requiring it.

## Consequences

Workflows and activities stay in C01 with idempotency keys on every mutation and replayed-outcome returns. C02 exposes reasoning as port-bound services callable from activities. Test discipline keeps replay determinism and idempotent-retry proof at the C01 boundary.
