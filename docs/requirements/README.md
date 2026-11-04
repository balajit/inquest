# Requirements standards — Inquest

Requirements are behavior, not implementation. Each requirement file (`REQ-<area>-<NNN>.md`) carries: ID, title, status (`draft → accepted → satisfied → retired`), the behavior stated as observable outcomes, acceptance criteria that a test can assert, and explicit non-requirements.

```text
## REQ-<ID>: <title>
Status: draft
Behavior: <what an operator observes, in plain verbs>
Acceptance:
- [ ] <assertable outcome with named fixture or golden>
- [ ] <failure-mode outcome, fail-closed where required>
Non-requirements: <what this explicitly does not cover>
Traces to: <design doc>, <component>, <test manifest>
```

Rules: one behavior per requirement; no solution language ("use X library"); every failure mode states the typed outcome; every requirement traces to a design and a test or it does not ship. Battery and golden cases count as acceptance evidence where they pin behavior. Retire, never delete: superseded requirements move to `retired` with the successor ID named.
