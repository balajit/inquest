## REQ-reasoning-003: Every turn and draft carries provability status

Status: accepted

Behavior: An operator observes each drafted claim labeled `cited`, `partial`, or `uncited`. Claims cite banked rows only; orientation context never cites. A claim with no citations is `uncited` by construction, forcing downstream abstention rather than silent confidence.

Acceptance:

- [ ] A draft with no citations stores `provability=uncited` (fixture: bare claim).
- [ ] A draft mixing banked citations with orientation-only material stores `partial`.
- [ ] A draft with all citations banked stores `cited`.
- [ ] A per-run account aggregates cited/partial/uncited counts from stored claims.

Non-requirements: Verification verdicts (verified/refuted) belong to the downstream proof path, not this requirement.

Traces to: `docs/design/c02-turn-loop-and-memory.md` (D4, D10), component `c02-reasoning`, `components/c02-reasoning/tests/test_c02_loop.py`.
