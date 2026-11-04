# Plans — Inquest

Plans execute in phases with working assemblies at every gate. Each plan names its components, their per-component verdicts, and its exit proof.

## Per-component verdicts (decided one at a time)

- **adopt** — logic and shell move near-verbatim behind a facade.
- **adapt** — logic kept, shell rewritten to the template.
- **defer** — port stubbed, no implementation this phase.

No fourth state. Verdicts are recorded per component before work starts; changing one mid-phase requires a note in the plan, not a quiet drift.

## Phase order

```text
Phase 0 scaffold → Phase 1 C03 + C05 → Phase 2 C04 + C02 + C08 →
Phase 3 C11 + C09 + C10 + C07 + C01 → Phase 4 thin edge
```

## Exit proof per phase

Boots, runs its component test manifests, and investigates at least one golden case end to end. Counts reconciled (files moved per component match the donor inventory). No phase closes with shims carried forward.

## Role prompts

`docs/plans/prompts/` holds the standing prompts for the three seats: `inquest-architect.md`, `inquest-developer.md`, `inquest-devops.md`. Prompts define scope, inputs, outputs, and refusal rules per role.
