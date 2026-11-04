## REQ-intake-001: Deterministic intake framing with idempotent accept

Status: accepted

Behavior: An operator observes every submitted problem produce one frozen, version-pinned frame (kind plus entity references) and one intake job with a disposition. Resubmitting the same problem returns the recorded frame and job instead of duplicating. Investigation-UUID references route to lookup, never to evidence lanes.

Acceptance:

- [x] Same tenant plus same problem text twice yields the same frame id and job (replay returns recorded; single job row).
- [x] A problem naming an investigation UUID frames as `lookup`, regardless of incident-like nouns.
- [x] A claim-free incident narrative frames as `incident` with extracted identifier references preserved.
- [x] Missing tenant or empty problem text refuses at the boundary with a typed error.

Non-requirements: Batch intake, vocabulary derivation from checkouts, and verification verdicts are explicitly out; vocabulary arrives as a follow-up.

Traces to: `docs/design/c08-intake-and-triage.md` (D1, D2, D3, D6), component `c08-intake`, `components/c08-intake/tests/test_c08_intake.py`.
