## REQ-reasoning-001: Agent turn loop executes bounded, auditable turns

Status: accepted

Behavior: An operator observes an investigation advance one turn at a time from a closed action vocabulary (pull evidence, write memory, draft claim, abstain). Each turn respects turn, token, and time budgets; a typed provider failure halts the run loudly instead of producing a judgment; resubmitting an executed turn returns its recorded outcome without duplicating rows.

Acceptance:

- [ ] A turn against a scripted provider completes with the scripted action and lands one `reasoning_turn` row (fixture: scripted provider + doubles).
- [ ] An exhausted turn budget stops the run with `done` set (fixture: `max_turns=1`).
- [ ] A typed provider failure (`timeout`, `unavailable`, `auth_failed`) raises and records the halt with `error_kind` set; no claim is drafted on a halted turn.
- [ ] Resubmitting the same `(tenant, investigation, turn_index)` returns the recorded row; table holds exactly one row for that turn.

Non-requirements: Model selection, prompt wording, and relevance ranking are not covered; the provider stays scripted until the live-proof slice.

Traces to: `docs/design/c02-turn-loop-and-memory.md` (D2, D3, D5), component `c02-reasoning`, `components/c02-reasoning/tests/test_c02_loop.py`.
