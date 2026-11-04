# C08 — Intake and Triage

Kind-B stateful service: the deterministic front door. One problem per call,
fingerprint identity, closed kind vocabulary with the lookup carve-out, one
job with a disposition, one validated dispatch intent for the sketched
orchestration seam.

## Boundary contract

- **Owns:** intake acceptance and idempotency, deterministic framing (kind,
  fingerprint, references), vocabulary-grounded reference kinds (`table`,
  `column`, `datasource`) over stored snapshots plus frozen profile terms,
  triage disposition, persisted frames and jobs, validated dispatch-intent
  recording with seam submission. Batch intake is landed per
  `docs/design/c08-batch-intake.md` (separate port, two passes, sequential,
  no migration): `accept_batch` validates the envelope with zero rows on
  failure, then accepts each item in order with repeats recorded as
  `duplicate`.
- **Does-not-own:** reasoning (C02), orchestration execution (C01),
  verification (downstream proof path), evidence retrieval (C04), profiles
  and grants (C11 — consumed, never defined).
- **Ships-as:** ports over frozen values. `IntakePort.accept` is
  deterministic; `RunDispatchPort.submit` is sketched here and implemented by
  C01 later. Lookup banking re-pulls cited rows as the current tenant. No in-memory stores in `src`.
- **Interfaces:** `interface.py` gains one port per build step; values,
  the two ports, and the claim-source seam land first, lookup banking lands
  with the frame pipeline. Requests and results are never shared across ports.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests (landed)
values plus ports: request, frame, job, disposition, dispatch sketch (landed)
frame pipeline: kind carve-outs, fingerprint, reference extraction, lookup banking (landed)
persistence: frame and job tables on the investigations chain, tenant RLS (landed)
determinism proof: replay identity, tenant symmetry, no live backends (landed)
dispatch wiring: validated intent per accepted job, seam submit (landed)
vocabulary derivation: grounded kinds, profile-frozen terms, v2 pins, replay stability (landed)
```

Each build step gates on template conformance, pure-core unit tests, and clean ruff, mypy strict, and pytest with the coverage floor held. Vocabulary derivation is landed per `docs/design/c08-vocabulary-derivation.md` (new frames pin `v2`; recorded `v1` frames replay untouched); batch intake is landed per `docs/design/c08-batch-intake.md` (envelope ordering, per-item replay, intra-batch duplicates, 525 pytest green).

## Data Storage

`intake_frame` and `intake_job` live on the investigations chain (migration `0006`, tenant RLS) with repository predicates asserting tenant on every row. The problem text itself is never stored — a bounded 500-char excerpt rides the frame for operators. `dispatch_intent` stays nullable until the intent follow-up lands.
