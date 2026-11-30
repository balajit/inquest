## REQ-triage-001: Triage turns carry a deterministic cause classification

Status: accepted

Behavior: An operator observes every completed triage turn carrying a cause classification alongside its evidence: exactly one primary cause from a closed vocabulary, zero or more ranked alternates with cited fact ids, and explicit next probes when evidence is insufficient. The loop supplies all three inputs — the compiled context, the predicate-replay record, and the config diff — and the classifier fetches nothing: no model calls, no port calls, no I/O, so the same inputs always produce the same output. Strategies evaluate in a fixed published order and the first match wins; every matching strategy is recorded, so a multi-match never silently drops a cause; insufficient evidence yields `unknown` with probes instead of a guessed cause.

The closed cause vocabulary is `session`, `cache`, `config`, `data`, `rule`, `runtime`, `env`, plus `unknown`. Each strategy matches one observable trigger pattern:

- session-wiring: request identifiers null across service hops, or a count drop between consecutive hop counts in the request lineage.
- cache-heuristic: a cache hit whose payload predates the incident state, or a forced-live miss where cache was expected.
- config-diff-hit: the config diff flips a key referenced by a citable compiled row.
- oracle-predicate-fail: predicate replay returns `PARTIAL` (rows postdate the incident timestamp with differing versions) or a predicate error.
- rule-content-heuristic: a rules-engine suppression-key hit, or an empty content list accompanied by engine messages.
- runtime-health: an auth null or timeout, a provider timeout, or an open breaker recorded in the turn's provider outcomes.
- env-scope-miss: a hierarchy parent-walk miss, or a scope medium outside the compiled medium set.

A cited fact id resolves by exact match to one citable row of the compiled context; orientation-only context never cites. Absence sections in the compiled context read as explicit unknowns, never as "nothing found". Without a golden pin for the scope, the config strategy passes and records an approval probe instead of comparing against a provisional baseline. The classification renders into the turn's planner section as non-citable orientation and rides the turn result; halted turns carry none.

Acceptance:

- [ ] Inputs matching two strategies classify under the earlier one, with the later match recorded as a ranked alternate in strategy order; no matching strategy goes unrecorded (fixture: dual-match golden with pinned strategy order).
- [ ] Inputs matching a single strategy yield that primary with its fact ids, and every fact id exactly matches a citable compiled row (fixture: per-strategy goldens, one per cause, each naming its trigger pattern).
- [ ] An empty compiled context with an empty replay and an empty config diff yields primary `unknown` with a non-empty probes list, each probe naming the missing evidence family or kind (fixture: empty inputs).
- [ ] Stale-only inputs (PARTIAL replay, nothing else) yield `unknown` with a flashback probe; a confident data cause never rides stale rows (fixture: stale-row replay).
- [ ] A config diff flipping a referenced key alongside matching compiled rows yields a `config` primary or alternate citing the config ref (fixture: flipped-key diff plus config rows).
- [ ] No golden pin for the scope yields no `config` cause; the result carries an approval probe naming the scope (fixture: provisional-only store).
- [ ] Malformed inputs (missing sections, unknown fingerprint references) yield `unknown` with probes; the classifier never raises (fixture: malformed inputs).
- [ ] Two classifications of identical inputs are equal field for field, with no ports, doubles, or I/O involved (fixture: determinism pair).
- [ ] A completed loop turn renders the classification in its planner section as non-citable orientation and stores it on the turn result; a halted turn stores none (fixture: loop turn with scripted provider).

Non-requirements: Prompt wording, model selection, remediation or dispatch actions, numeric confidence scores (ranking is ordinal, never probabilistic), learned weights or thresholds, per-strategy signal-extraction details (thresholds, windows, and parse rules are implementation detail pinned by strategy unit tests, not by this requirement), and flashback replay itself (covered by the predicate-replay slice) are not covered. The classifier proposes causes; it never executes fixes.

Traces to: `docs/design/triage-triad-branches-predicates-config.md` (D6, D7), component `c02-reasoning` (new pure classifier beside the compiler; loop insertion between compile and prompt), `components/c02-reasoning/tests/test_c02_classifier.py` (strategy table plus invariants), `components/c02-reasoning/tests/test_c02_loop.py` (insertion plus planner-section rendering).
