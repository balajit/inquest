# Design standards — Inquest

Every design doc is implementer-ready: an implementer follows it without guessing. Structure, in order:

1. `# Design: <name>` — change name and scope.
2. `## Context` — current state, conventions, what this builds on.
3. `## References` — sources reviewed, one sentence each.
4. `## Goals / Non-Goals` — bulleted, both sections.
5. `## Decisions` — numbered `D1, D2, …`; each states the choice, shows the contract (interface signatures, schemas, template skeletons — never production business logic), names the rejected alternative, and notes trade-offs.
6. `## Data Storage` — full model definitions for new/changed persistence (identity, FKs, timestamps, constraints).
7. `## Data Structures` — input and output schemas, separate models, never shared.
8. `## Interfaces` — REST/MCP/CLI/builders/ports tables with error responses.
9. `## Implementation Detail` — assembly order, builders, background tasks, settings; structural skeletons only.
10. `## Migrations` — creation order, no dual-schema readers.
11. `## Testing Philosophy` — prose per area (core, contract, replay, durable, edge).
12. `## Documentation Plan` — prose per file, audience named.
13. `## Risks / Trade-offs` — `###`-per-risk with **Risk:** and **Mitigation:** paragraphs.
14. `## Accessibility` — for any user-facing surface (help text, non-color cues, keyboard access, actionable errors).

Component map in `mermaid` where the design touches more than one component. Name the docs change (which architecture/design/requirements files move with the change). No `design.md` lands without its decisions traceable to requirements in `docs/requirements/`.
