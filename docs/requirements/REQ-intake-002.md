## REQ-intake-002: Validated dispatch handoff to orchestration

Status: accepted

Behavior: An operator observes every accepted job carry one validated dispatch intent (action, target, capability, resource, idempotency key) shaped for the orchestrator. The intake side records the intent; execution belongs to the sketched orchestration seam, which stays stubbed until C01 lands.

Acceptance:

- [x] An accepted job stores exactly one dispatch intent with tenant, capability, and dispatch key set.
- [x] Resubmission replays the recorded intent; no second intent is stored.
- [x] A duplicate problem dispositions to the original job instead of creating work.
- [x] The orchestration seam accepts the intent shape through the scripted fake.

Non-requirements: Execution, retries, and workflow state belong to C01 and are not covered; batch dispatch is out with batch intake.

Traces to: `docs/design/c08-intake-and-triage.md` (D4, D5), component `c08-intake`, `components/c08-intake/tests/test_c08_ports.py`.
