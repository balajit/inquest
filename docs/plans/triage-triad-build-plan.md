# Plan: Triage triad implementation

Status: design accepted, build sequenced. Each phase runs under explicit go, in the order recorded under Next sequencing.

## Source of truth

- Design: `docs/design/triage-triad-branches-predicates-config.md` (D1–D7, Impact Analysis seams 1–6).
- Impact map: `docs/plans/triage-triad-impact-analysis.md` (callers, readers, writers, tests, migrations, doubles per seam).
- Requirements: `docs/requirements/REQ-triage-001.md` — owed before Phase 4 lands (classifier acceptance); learning prose is the interim source.
- Ledger: `docs/plans/recommendations.md` triad entries (design acceptance, REQ owed, migration sequencing).

## Preconditions (already met 2026-11-11)

```text
Analyzer sweep work landed (commit c6c2c31): 0018_table_failure_ledger on the
investigations chain is committed, so 0019_config_snapshot is the next free number.
Working tree clean. Gates green at plan time: ruff, mypy strict 328 files,
pytest 1274 passed 7 skipped, dev PG/ES healthy.
Correction carried: design D3 misspells the Oracle row-change pseudocolumn; the build uses ORA_ROWSCN.
```

## Worklist

### Phase 1 — Java branch facts (D1)

- New `src/inquest/code_intel/java/branches.py` (if/conditional/switch plus boolean binary/unary visitors; generic recursion otherwise), new `src/inquest/code_intel/branches.py` (`BranchFact`, `BranchRequest`, `BranchResult`, `CodeBranchPort`, service, sixth builder member with same-commit unpack updates), SUPPORTS registration.
- Inline-corpus goldens in `components/c05-code-intelligence/tests/test_c05_branches.py` (deviation from the design's fixture-tree note, recorded here: shared `sample-java/` trees pin facts counts, so branch goldens live inline per the boundary-test precedent).
- Capabilities golden update in the same commit (`test_c05_capabilities.py:15-92`, new `branch`/`condition` kinds).
- Port-logging boundary tests (`traced`/`timed`, DEBUG plus terminal line, no payload text) plus the `_LOGGERS` entry.
- Gates: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src/`, `uv run pytest -q`.
- Exit: branch service resolves fixtures deterministically; zero production callers yet (no fanout wiring in this phase).

### Phase 2 — Predicate replay extension (D2 + D3)

- `PlannedFilter.op` gains range/comparison/`in`/`between`; `PlanReason` gains `WINDOW`, `MAX_EFFECTIVE`, `MAX_LEVEL`; `_filters_for` range/date mapping; `build_statement` arms on the allowlisted `sa.Table` path; verbatim bind logging; dormant validated `as_of` on `DiagnosticQuestion`; `PARTIAL`-with-versions rule (uses `ORA_ROWSCN`, not the design's typo).
- `validate_select_only` matrix extended (new shapes accepted or every new plan fails closed); `template_hash` stability re-pinned (values stay out).
- Planner matrix rows per op and reason in `test_c06_diagnostics.py`; no bank schema change; no new runner double (real runner over scripted ports, per precedent).
- Live proof: shopboot stack replay with incident binds versus live binds diverges to `PARTIAL` with bind diff. DONE 2026-11-11: `test_diagnostic_temporal_window_live_stdio` — window/max-effective/max-level plans execute against live PG (effective window row returned), incident `as_of` without flashback marks `PARTIAL` with flashback note; `shop.sql` carries `valid_from`/`valid_to`/`level`. Residual: `test_diagnostic_row_family_live_stdio` and `test_evidence_triage_shopboot` 503 on `/v1/evidence/retrieve` ("auth services not configured") — proven pre-existing on pristine HEAD via stash, same root cause in both modules; Crystal live rows arrive as one opaque `output` cell (repr envelope), so live snippets assert envelope substrings. Both logged OPEN in `docs/plans/recommendations.md`.
- Gates: same four (green 2026-11-11: 1297 passed, 7 skipped; ruff/mypy clean) plus `uv run pytest tests/integration -q` (shopboot MCP modules must stay green — new temporal test green; row-family red pre-existing, see residual).
- Exit: window/max-effective/max-level predicates replay against live rows; stale rows mark `PARTIAL`, never a confident DATA/CODE claim.

### Phase 3 — CONFIG snapshots plus sixth family (D4 + D5) — DONE 2026-11-11

- Migration `0019_config_snapshot.py` (investigations chain, RLS, uq tenant/scope/fingerprint, ix tenant/scope/taken, no backfill, 90-day TTL plus janitor). DONE: plus `digests` JSON column (raw-value sha256 per key — see deviation note).
- `ConfigSnapshotPort` plus `DbConfigSnapshotStore` (capture via `order_configs`/`merge_configs` with enforced `redact_value`, `get`/`put`/`touch`/`diff`, golden promotion explicit, provisional otherwise). DONE as `capture`/`get`/`diff`/`promote` plus async twins: capture subsumes put-or-touch (touch on fingerprint match, D7 idempotency); `is_golden` pin per scope; single golden enforced in repo promote. Deviation from D4 file placement: domain plus port live in `src/inquest/runtime/config_store.py`, but the store lives in `runtime/persistence/stores.py` next to `DbCatalogStore` — a store in `config_store.py` would have created a persistence↔domain import cycle; the one-port-one-store seam is unchanged.
- Secret-rotation finding (implemented, not deferred): redacted-equality blinds secret flips, so fingerprints and flip digests cover RAW values while stored payloads stay redacted. Digest preimage caveat (low-entropy brute force) documented on `_value_digest`. Flip detection compares digest maps; values surface only for non-secret keys.
- `EvidenceSource.CONFIG` with both order mirrors (`selector.py`, `gateway.py`), `_collect_config` in fanout, builder log line; compiler untouched (exact-ref branch covers `path:key` refs). DONE: grant `("config.read", scope, key)` per row mirroring TABLE; capture-on-read in the collector; `config.read` grant issued in `serve.py`; `PollerDeps.configs` janitor wired (guarded, default None).
- Doubles: `ScriptedConfigSnapshots` plus contract in `tests/doubles/`; secret-shaped redaction fixtures (a redaction failure is a P0, not a follow-up). DONE: contract runs against real store plus fake; P0 redaction assertion plus no-raw-secret-in-JSON assertions in the contract.
- Golden diff goldens (flipped keys with digests, never raw secret-shaped values). DONE: `test_diff_golden_flipped_keys_with_masked_secrets` pins full digests for 8080→9090 plus masked secret flip.
- Gates: same four (green 2026-11-11: 1315 passed, 7 skipped; ruff/mypy clean) plus migration upgrade/downgrade SQL tests, env-gated live-PG isolation (skipped, no DSN — same as baseline), integration suite with new family row in `tests/integration/README.md` (README row updated; `test_evidence_routes` seeds a CONFIG row; `test_evidence_fanout_serves_config_family` proves the real store plus fanout).
- Residual: the HTTP retrieve route 503s without auth services on pristine HEAD (verified via stash), so the new integration proof calls the gateway directly instead of HTTP; `test_evidence_routes`/`test_evidence_fanout` HTTP tests plus both triage HTTP modules stay red on the same pre-existing 503. No new red vs baseline.
- Exit: capture/touch/diff round-trips on sqlite; grant-refusal mapping proven; store-write failure fails closed with a failure-path test. MET.

### Phase 4 — Ordered classifier (D6, requires REQ-triage-001 — REQ accepted 2026-11-11; DONE 2026-11-11)

- `docs/requirements/REQ-triage-001.md` lands first (strategy order, primary-plus-alternates invariant, unknown-with-probe invariant); no code until the requirement exists. ACCEPTED 2026-11-11: reviewed for implementability — strategy triggers defined as observable patterns in role terms, replay/fact-id/probe semantics pinned, multi-match recording replaces the unbuildable tie checkbox, golden-absent rule added; nine acceptance checkboxes. Phase 4 code may proceed.
- Pure `classify(compiled, replay, config_diff)` in `src/inquest/reasoning/classifier.py` with a unit strategy table (order, first-match-wins, ties record alternates, explicit unknown). DONE: seven strategies over compiled/replay/diff; data suppressed on stale pulls; heuristic tiers match word conjunctions scoped to non-config families; runtime matches absence reasons structurally. No ports, no I/O.
- Loop insertion between compile and prompt with planner-section rendering (non-citable orientation); `TurnResult` gains the optional classification field with replay coverage. DONE: classify→attach→prompt; field threaded through dispatch/handlers; `TurnRecord` plus `reasoning_turn.classification` JSON column (migration `0020`) so replays return the recorded verdict; halted turns carry none.
- Plumbing notes: `EvidenceResult.config_diff` (computed best-effort by fanout, compiler ignores it); ROW partial pulls emit a `partial` miss marker alongside rows (renders as a limitation absence, feeds the stale rule); runtime-health matches timeout/auth/unavailable/ungranted absence reasons; runtime and flashback facts are empty by construction (the absence is the evidence).
- Gates: same four (green 2026-11-11: 1340 passed, 7 skipped; ruff/mypy clean); `test_c02_loop.py` existing tests pass unchanged (two tests added, none weakened); log-assertion tests untouched (no note changes, classifier has no logger).
- Exit: deterministic primary plus ranked alternates on scripted inputs (23 classifier goldens); unknown with probes when evidence is insufficient. MET.

### Phase 5 — Integration and ledger close — DONE 2026-11-11

- Full `uv run pytest tests/integration -q` against live backends; suite README manifest rows for the new family and replay proofs; a new skip versus baseline is a finding, never background noise. DONE: tree 15 failed / 10 passed / 23 skipped vs pristine baseline 15 failed / 8 passed / 23 skipped — identical failure and skip sets, zero delta. All 15 failures are the pre-existing auth-services 503 pattern (verified via stash per module family); the +2 passes are the new direct proofs (temporal window, config family). No new red, no new skip.
- Docs move: C05 component README (branch port documented in Phase 1), integration README (config family row plus preloaded-row counts in Phase 3), C02/C06 interface exports (classifier + config-store surfaces, this phase); architecture notes: no boundary moved — no new ports on manifests, no new routes, classifier pure, evidence shapes only gained optional fields.
- Ledger: triad build/design/sequencing entries implemented-and-removed with gate evidence in this plan; the three session OPENs (route 503 single + blast radius, Crystal opaque cell) explicitly carried — route-tier auth gap is out of triad scope, direct-gateway proofs hold the line.
- Gates: same four (green 2026-11-11: 1340 passed, 7 skipped units; ruff/mypy clean; integration delta zero).

## Next sequencing (explicit go per item)

- Phase 1 now; Phases 2 and 3 may run in parallel once Phase 1 lands (independent seams, shared only on the capabilities golden — coordinate that file).
- Phase 4 only after REQ-triage-001 exists.
- Phase 5 closes each phase, not just the end: integration runs at every phase completion per the operating contract.
- Deferred, in order: flashback `as_of` wrapper (needs DBA answer), Python branch envelopes, Drools extraction, price-math verifier, CACHE/TRACE families, negative-evidence fact store.

## Explicitly out of this plan

- Any flashback wiring beyond the dormant validated field.
- RLS on/off changes, Temporal migration of any poller, dual-schema readers.
- New edge routes (none needed), new Kind-B components, prompt wording or model selection.
- Weakening any golden to make red green — a red golden is a finding to investigate, and the capabilities snapshot updates only with a reviewed diff.
