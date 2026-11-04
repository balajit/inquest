# C02 — Reasoning Core

Kind-B stateful service: the agent drives the investigation; the turn loop, evidence, and memory exist to serve its turns. A secondary path ascertains how much of the agent's output can be proved. No prompt caching, no compiled-context cache (refused: per-turn mutating state, no trigger).

## Boundary contract

- **Owns:** closed agent-action vocabulary, turn loop with budgets, deterministic context compilation (bounded, ordered, provenance-labeled), cross-family dedup and ranking, memory and planner-state persistence, per-turn provability accounting (cited, partial, uncited). Provider outages surface as typed reasoning failures that halt the turn.
- **Does-not-own:** evidence retrieval (C04), grants and profiles (C11), claim verification and certificates (downstream proof path; consumed as a stub port until it lands), intake framing (C08; frames consumed by reference, never redefined), orchestration (C01), any edge surface.
- **Ships-as:** services over ports. `ProviderPort` takes a verbatim prompt and returns a typed completion or raises a typed failure; `ContextCompilerPort` is deterministic; `MemoryPort` is DB-backed in production with fakes confined to tests (no in-memory store in `src`); `ClaimVerificationPort` stays stubbed until the proof kernel lands.
- **Interfaces:** `interface.py` gains one port per build step (provider, compiler, memory, verification stub land with values first). Requests and results are never shared across ports.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests (landed)
values plus ports: turn, context, claim, memory, provider, verification stub (landed)
context compiler: deterministic sections, cross-family dedup, misses explicit (landed)
turn loop: budgets, halt-on-typed-failure, idempotency, replay determinism (landed)
persistence: turn, memory, and claim tables on the investigations chain (tenant RLS) (landed)
first live proof: loop drives a real investigation end to end, provider scripted
```

Each build step gates on template conformance, pure-core unit tests, and clean ruff, mypy strict, and pytest with the coverage floor held. The proof path (verification, forensics, banking concluded runs, reporting verified conclusions) stays downstream; this component emits claims structured for it.

## Data Storage

Three tables on the investigations chain (tenant RLS, migration `0005`): `reasoning_turn` (natural plus explicit idempotency keys), `reasoning_memory` (planner snapshot and working sets keyed per investigation, transcript entries immutable), `reasoning_claim` (at most one draft per turn, the future input to verification). Repositories take sessions and assert tenant on every predicate; stores own sessions. No boundary cache: compiled context is rebuilt per turn, and prompt-safety outcomes are never cached.
