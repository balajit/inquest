## REQ-reasoning-002: Two-region memory preserves plan and conversation

Status: accepted

Behavior: An operator observes two separately disciplined memory regions per investigation. The `planner` region holds evidence strategy (agenda, visit marks, focus terms) with loop-owned bookkeeping. The `working` region holds the agent's judgment (hypothesis set) plus an immutable per-turn transcript of full completions. An oversized working write prunes deterministically by stated priority and records what was dropped; the transcript is never pruned.

Acceptance:

- [ ] Planner and working writes round-trip per `(tenant, investigation, key)`; replay returns stored rows unchanged (fixture: scripted memory).
- [ ] A model proposal touching bookkeeping keys (`visited_refs`, `provability`) has those keys discarded while accepted fields persist.
- [ ] An oversized working write prunes `open` last and records dropped ids plus policy `priority-v1` in the turn note.
- [ ] A transcript entry written for turn N reads back byte-identical after turn N+1 writes.

Non-requirements: No in-memory store exists in `src`; relevance ranking over memory is not covered.

Traces to: `docs/design/c02-turn-loop-and-memory.md` (D6, D7, D8, D9), component `c02-reasoning`, `components/c02-reasoning/tests/test_c02_memory.py`.
