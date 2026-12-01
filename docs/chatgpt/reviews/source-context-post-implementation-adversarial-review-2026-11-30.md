# Post-implementation Adversarial Review: Source-Inspection Port and Route-Map Provenance

**Review date:** 2026-11-30
**Reviewed revision:** `1b50923ad941cccf6dd673a8fc107ab020aa8dee` (branch `review/evidence-agent-adversarial-2026-11-30`)
**Review scope:** The implementation that closed the prior agent-source-context adversarial review (see `agent-source-context-adversarial-review-2026-12-01.md`, CXT-01 through CXT-04) — specifically `src/inquest/routing/source_inspection.py`, `src/inquest/routing/context_version.py`, and `src/inquest/routing/graph_tools.py`.
**Review mode:** External review text, pasted into this session and filed verbatim below. Not independently re-run by the reviewer at review time; disposition and verification in this document were produced by the remediation session that implemented the fixes.

## Original review text

> # Remediation: Post-implementation adversarial review of commit `1b50923`
>
> Implement the findings in the adversarial review of commit `1b50923ad941cccf6dd673a8fc107ab020aa8dee` on branch `review/evidence-agent-adversarial-2026-11-30`.
>
> Follow the repository's `AGENTS.md` and `docs/chatgpt/README.md` instructions. Read the current code and existing tests before changing anything. Treat the review findings below as hypotheses to verify against the current branch, not as permission to make blind edits.
>
> ## Objectives
>
> Fix all six findings below, add regression tests that demonstrate the original failure and the corrected behavior, and update the review/issue ledger with accurate resolution statuses.
>
> ### P1-01 — Source search must report incomplete results accurately
>
> **Affected areas:**
> - `src/inquest/routing/source_inspection.py`
> - `src/inquest/runtime/checkout.py`
>
> Current concern: Search can return `truncated=False` and `total=len(hits)` even though `rank_hits(..., limit=request.limit)` has discarded candidates. Checkout ingestion also caps the corpus at 200 files and 512 KiB per file, but skipped-file information is not reflected in search completeness.
>
> Implement:
> - Count matching candidates before applying the result limit where feasible.
> - Otherwise, conservatively report truncation when the result limit or corpus limits could have hidden matches.
> - Propagate checkout incompleteness and skipped-file counts into the search result.
> - Distinguish a complete no-match from a no-match against an incomplete or unsupported corpus.
> - Do not claim a precise total unless it is actually known.
>
> Tests must cover:
> - More matching files than the configured result limit.
> - More than 200 eligible files.
> - Oversized files.
> - Unsupported-language-only repositories.
> - Exact-limit results.
> - Complete no-match versus incomplete no-match.
>
> ### P1-02 — File-range retrieval must be I/O-bounded
>
> **Affected area:** `src/inquest/routing/source_inspection.py`
>
> Current concern: `file_range()` reads the entire file and splits it into lines before applying response limits. The output is bounded, but memory and I/O are not.
>
> Implement:
> - Incremental file reading.
> - Stop reading when the requested range and byte budget are satisfied.
> - Detect whether more requested content exists without loading the entire file.
> - Validate constructor/configuration limits so zero, negative, or excessive values cannot disable bounds.
> - Preserve correct line numbering, encoding error behavior, and truncation semantics.
>
> Tests must cover:
> - Very large files.
> - Long individual lines.
> - Byte-limit truncation.
> - Line-limit truncation.
> - Invalid limits.
> - Evidence that the implementation does not consume the entire file when it need not.
>
> ### P1-03 — Strengthen source secret redaction
>
> **Affected area:** `src/inquest/routing/source_inspection.py`
>
> Current concern: Common secret assignments can bypass the current regular expressions, including short quoted values, trailing comments, and compound key names.
>
> Improve redaction to handle:
> - `password = "abc"`
> - `password: abc # comment`
> - `client_secret = "hunter2"`
> - `API_TOKEN=abc123 # comment`
> - Environment variable assignments.
> - YAML, JSON, and Java properties.
> - Mixed-case and compound secret-key names.
> - Short quoted and unquoted values.
> - Trailing comments and common whitespace variations.
>
> Do not treat heuristic redaction as a complete security boundary. Keep credential-bearing files excluded or otherwise protected where appropriate. Do not broaden retrieval permissions merely because a redactor exists.
>
> Tests must verify that secret values are not returned, while ordinary non-secret source content remains usable. Include adversarial variations, not just the exact examples above.
>
> ### P1-04 — Reject missing or incompatible route-map provenance
>
> **Affected area:** `src/inquest/routing/context_version.py`
>
> Current concern: A route map with an empty `registry_digest` can pass validation because the comparison only runs when both expected and actual digests are non-empty. `RepositoryContextVersion` also carries inventory and source revision information that is not fully validated or propagated.
>
> Implement:
> - Treat missing required provenance as unavailable or stale, not as successful validation.
> - Validate every provenance field for which an independent expected value is available.
> - Never mark an artifact verified merely because a comparison could not be performed.
> - Propagate the context version and selected route-map digest to the appropriate result or trace boundary, or narrow the implementation's claims to what is genuinely validated.
> - Keep independent corpus-digest validation OPEN until a real independent source exists.
>
> Tests must cover:
> - Populated route map with an empty registry digest.
> - Missing required provenance.
> - Mismatched registry digest.
> - Mismatched inventory/source revision where independently verifiable.
> - Context-version propagation to the intended result/trace boundary.
> - No false verified status when expected provenance is unavailable.
>
> Do not invent an independent digest source or use a value derived from the same artifact as proof of its own freshness.
>
> ### P2-05 — Report per-edge path truncation in `routes.by_path`
>
> **Affected area:** `src/inquest/routing/graph_tools.py`
>
> Current concern: The tool limits matching paths per edge but only calculates truncation from the number of returned edges. One edge with more than `_MAX_PATH_RESULTS` matching paths can therefore be silently truncated while the overall result says `truncated=False`.
>
> Implement:
> - Track truncation within each edge.
> - Report the total number of matching operations when known.
> - Expose per-edge truncation or an equivalent unambiguous result contract.
> - Ensure aggregate truncation includes per-edge truncation.
>
> Test a single edge with more than 20 matching operations, and verify the result cannot be interpreted as complete.
>
> ### P2-06 — Digest the actual returned search snippet
>
> **Affected area:** `src/inquest/routing/source_inspection.py`
>
> Current concern: The snippet is redacted before returning, but `content_digest` is calculated from the original unredacted snippet.
>
> Implement:
> - Calculate the digest from the exact redacted snippet returned to the caller.
> - Ensure the digest contract is documented and consistent.
> - Do not expose an unredacted-content digest through this field.
>
> Test by recomputing the digest from the returned snippet and asserting equality.
>
> ## Additional test-quality correction
>
> Review `test_revision_change_between_calls_is_reported_not_silently_mixed`.
>
> The existing test appears to test a single result from a resolver returning a different revision, rather than actually making two calls across a revision change.
>
> Replace or supplement it with a genuine cross-call scenario:
> 1. Make a first call against revision A.
> 2. Change the resolver/context to revision B.
> 3. Make a second call.
> 4. Assert the system detects the revision change and does not silently mix results or claim consistency.
>
> ## Preserve the intentionally deferred architecture
>
> Do not claim or implement misleading stand-ins for the OPEN CXT items.
>
> In particular:
>
> - **CXT-03 remains PARTIAL/OPEN:** There is no persistent tenant/repository-to-current-checkout-and-revision mapping. Onboarding clones are ephemeral. Source inspection is not wired into live investigations. Symbol, reference, dependency, and test retrieval remain unimplemented.
> - **CXT-04 remains PARTIAL/OPEN:** Independent corpus-digest validation is not possible without an independent corpus-digest source. Do not manufacture one or claim complete provenance validation.
> - Do not add a fake persistent checkout resolver, fabricated revision authority, or placeholder symbol/reference tools.
> - Do not wire source inspection into live investigations as part of this task.
>
> The goal is to make the implemented, bounded source-inspection components honest and safe—not to pretend the deferred architecture exists.
>
> ## Regression and verification requirements
>
> 1. Add focused tests for every finding, including adversarial edge cases.
> 2. Run the narrow affected test modules first.
> 3. Run the full unit suite.
> 4. Run the integration suite.
> 5. Run Ruff lint and format checks.
> 6. Run mypy.
> 7. Report exact commands and actual results. Do not report a check as passing unless it was executed successfully.
> 8. If a check cannot be run, state why and identify the remaining verification risk.
>
> ## Review documentation
>
> Update the relevant adversarial review and OPEN issue ledger.
>
> For each finding, record:
> - Status: FIXED, PARTIAL, OPEN, or NOT APPLICABLE.
> - Exact code changes.
> - Regression test names.
> - Verification commands and outcomes.
> - Remaining limitations and follow-up work.
>
> Keep CXT-03 and the independent corpus-digest portion of CXT-04 explicitly OPEN/PARTIAL. Do not silently downgrade severity or mark findings fixed solely because an interface or test stub exists.
>
> ## Constraints
>
> - Preserve the intentionally unauthenticated scratch endpoint. Do not add authentication or remove its scratch-testing behavior.
> - Follow existing project architecture and conventions.
> - Avoid unrelated refactors.
> - Do not add migrations unless necessary and justified.
> - Do not create a PR unless explicitly requested.
> - Do not commit or push unless explicitly requested.
>
> ## Final report
>
> When finished, provide:
> 1. Summary of changes by finding.
> 2. Files changed.
> 3. Regression tests added and their names.
> 4. Exact verification commands and results.
> 5. Updated status of each CXT item and each new finding.
> 6. Remaining risks, deferred work, and architectural blockers.
> 7. Confirmation that source inspection remains unwired to live investigations and that no fake persistent checkout or independent corpus-digest source was introduced.
>
> Prioritize correctness, truthful completeness reporting, bounded resource consumption, and protection of secrets over implementation breadth.

## Disposition

| Finding | Status | Code changes | Regression tests |
|---|---|---|---|
| P1-01 | **FIXED** | `src/inquest/routing/source_inspection.py`: `search()` rewritten to run an unbounded `CodeSearchRequest` (`limit=max(len(corpus.documents), 1)`) before slicing to `self._max_search_hits`, so `total` is the true candidate count, never inferred from `len(hits)`. `SourceSearchResult` gained `corpus_incomplete: bool` and `skipped_file_count: int`, sourced from `CheckoutCorpus.skipped` (`src/inquest/runtime/checkout.py`, unchanged — its existing `skipped` field already records file-count-cap and oversized/unreadable skips). New `_root_has_any_file()` distinguishes `unsupported` (files exist, none in a recognized suffix) from `available_empty` (checkout genuinely has no files). `truncated = result_limited or corpus_incomplete`, so an incomplete corpus forces `truncated=True` even at zero visible hits. | `tests/routing/test_source_inspection.py`: `test_search_total_reflects_true_candidate_count_above_limit`, `test_search_exact_limit_boundary_is_not_falsely_truncated`, `test_search_reports_corpus_incomplete_when_checkout_skips_an_oversized_file`, `test_search_reports_corpus_incomplete_when_checkout_exceeds_the_file_count_cap`, `test_search_on_unsupported_language_only_checkout_reports_unsupported`, `test_search_on_genuinely_empty_checkout_reports_available_empty`, `test_search_with_complete_corpus_and_no_matches_is_not_marked_incomplete`, `test_search_with_no_matches_against_an_incomplete_corpus_is_distinguished` |
| P1-02 | **FIXED** | `src/inquest/routing/source_inspection.py`: new `_read_bounded_line_range()` reads the target file line-by-line via the file object's own iterator, stopping as soon as the capped line range (`min(end_requested, start + max_lines - 1)`, plus a one-line peek to detect "more content exists") or the byte budget is satisfied; the file handle is never fully materialized. `file_range()` now calls this helper instead of `resolved_path.read_text(...).splitlines()`. `LocalSourceInspectionReader.__init__` validates `max_search_hits ∈ [1, 500]`, `max_file_lines ∈ [1, 20000]`, `max_file_bytes ∈ [1, 10_000_000]`, raising `ValueError` outside those bounds — a misconfigured zero/negative/excessive value cannot disable the cap. | `test_file_range_does_not_materialize_the_whole_file_for_a_small_range` (2,000,000-line file; a `Path.open` spy proves the underlying iterator advances at most ~20 times, not 2,000,000), `test_bounded_line_range_truncates_on_line_cap_when_more_content_exists`, `test_bounded_line_range_truncates_on_byte_cap`, `test_bounded_line_range_handles_a_single_very_long_line` (~2 MB single line bounded by the byte cap), `test_local_source_inspection_reader_rejects_limits_outside_bounds` (zero/negative/excessive for all three limits), plus the pre-existing `test_file_range_enforces_line_cap_and_marks_truncation` continues to pass unchanged. |
| P1-03 | **FIXED** | `src/inquest/routing/source_inspection.py`: `_SECRET_KEY_RE` rewritten with alphanumeric-boundary lookarounds (`(?<![A-Za-z0-9])...(?![A-Za-z0-9])`) instead of `\b`, so an underscore/hyphen joiner (`client_secret`, `API_TOKEN`, `db-password`) no longer hides the token, while a longer word that merely starts with the token (`secretary`, `tokenizer`) still does not match because the immediately following character is alphanumeric. `_QUOTED_RE` floor of 6+ characters removed (now matches any non-empty quoted span, catching short values like `"abc"`). `_BARE_VALUE_RE` rewritten from an end-of-line-anchored, 6+-character pattern to `[:=]\s*([^\s'"#]+)`, stopping at whitespace or a `#` comment marker instead of requiring the value to end the line — this fixes both the "short value" and "trailing comment" failures in one change. `_mask_bare_value` now uses `re.sub` globally instead of masking only the first match, so multiple assignments on one line are all redacted. | `test_redact_source_text_handles_adversarial_secret_shapes` (parametrized: `password = "abc"`, `password: abc # comment`, `client_secret = "hunter2"`, `API_TOKEN=abc123 # comment`, `export SECRET_KEY=abc123`, JSON `"password": "hunter2hunter2"`, two assignments on one line), `test_redact_source_text_leaves_ordinary_non_secret_lines_untouched` (parametrized: `secretary`, `tokenizer_config`, ordinary code, a comment containing an unrelated word), `test_redact_source_text_masks_both_assignments_on_one_line`, plus the pre-existing `test_secret_bearing_text_is_redacted_before_leaving_the_port` and `test_redact_source_text_masks_known_secret_shapes` continue to pass unchanged. |
| P1-04 | **FIXED** | `src/inquest/routing/context_version.py`: `validate_route_map()` — when `context.registry_digest` is non-empty (an independent expected value is known) but `route_map.registry_digest` is empty, this is now rejected as `unavailable` with detail `"route map missing registry_digest"`; previously the comparison was skipped entirely (both-non-empty guard), so an empty actual digest silently passed. Docstrings on the module and `validate_route_map` now state the exact validated scope: tenant identity and `registry_digest` compatibility only; `inventory_digest` and `source_revisions` are pinned and propagated (see below) but have no independent counterpart on `RouteMap` to compare against — confirmed by inspection of `src/inquest/registry/route_map.py`, which carries no `inventory_digest` or per-repo `source_revision` fields, so there is nothing to independently validate those two fields against today. The "mismatched inventory/source revision where independently verifiable" test case from the review is therefore **NOT APPLICABLE** under the current `RouteMap` schema — recorded as such rather than fabricated. `src/inquest/routing/model.py`: `RoutingResult` gained `route_map_digest: str` (propagation target). `src/inquest/routing/services.py`: `route_map_digest = route_map.digest if route_map is not None else ""` computed once validation completes, logged at the validation point (`"route-map validated tenant_id=%s frame_id=%s status=%s detail=%s route_map_digest=%s"`), and threaded through every terminal return (`_finish_hints`, `_finish_unparseable`, `_finish_text`, and the budget-exhausted/`unsupported_provider` paths) so it reaches both the trace boundary (log line) and the result boundary (`RoutingResult.route_map_digest`). | `tests/routing/test_context_version.py`: `test_populated_map_with_empty_registry_digest_is_rejected_not_verified`, `test_missing_required_provenance_never_reports_verified`, `test_source_revisions_are_propagated_not_independently_validated` (documents the N/A case), `test_no_independent_digest_source_is_fabricated`; pre-existing `test_registry_digest_mismatch_is_rejected_as_stale` and `test_corpus_digest_mismatch_is_rejected_as_stale_when_known` continue to pass unchanged. `tests/routing/test_route_map_staleness_integration.py`: added a `result.route_map_digest == ""` assertion to the existing stale-map test, plus new `test_accepted_route_map_digest_propagates_to_routing_result` (propagation to the result boundary). |
| P2-05 | **FIXED** | `src/inquest/routing/graph_tools.py`: `routes_by_path()` rewritten to compute `(edge, hits)` pairs up front, track `any_edge_truncated` (true when any single edge's own matching-path count exceeds `_MAX_PATH_RESULTS`) and `operation_matches_total` (the uncapped sum of every edge's matching-operation count, not just the returned rows), and report `paths_truncated`/`paths_total` per row. Top-level `truncated = len(rows) < total or any_edge_truncated` — previously only the first term was checked, so one edge with more than `_MAX_PATH_RESULTS` matches could be silently truncated while the aggregate result said `truncated=False`. `src/inquest/routing/tools.py`: `ROUTES_BY_PATH_TOOL` description updated to document the new per-edge fields. | `tests/routing/test_graph_availability.py`: `test_single_edge_with_many_matching_paths_reports_truncation` (one edge, >20 matching operations, asserts `truncated=True` and the per-edge `paths_truncated`/`operation_matches_total` fields are consistent with the uncapped count), `test_routes_by_path_dispatcher_reports_per_edge_truncation` (same scenario through the tool dispatcher). |
| P2-06 | **FIXED** | `src/inquest/routing/source_inspection.py`: new `_build_search_hit(provenance, hit)` helper computes `redacted_snippet = redact_source_text(hit.snippet)` first, then `content_digest=_digest(redacted_snippet)` — the digest is taken from the exact text placed in `SourceSearchHit.snippet`, never from `hit.snippet` before redaction. `search()` now builds every returned hit through this helper. The existing `file_range()` path already digested post-redaction text (`_digest(text)` after `redact_source_text(...)`) and was not changed, since it did not share this bug. | `test_search_hit_digest_commits_to_the_exact_redacted_snippet_returned` (recomputes `sha256(hit.snippet)` and asserts equality with `hit.content_digest`; also asserts the digest differs from a digest of the raw unredacted snippet shape, proving the digest was not taken pre-redaction), `test_file_range_digest_commits_to_the_exact_redacted_text_returned` (same recomputation proof for the `file_range` path, which already behaved correctly — regression-proofs it going forward). |
| Test-quality: `test_revision_change_between_calls_is_reported_not_silently_mixed` | **FIXED** | `tests/routing/test_source_inspection.py`: rewritten from a single `file_range()` call against a resolver hard-coded to return one fixed (root, revision) pair, to a genuine two-call scenario — a mutable `state` dict backs the resolver; the first call runs against `fixture_repo`/`cafef00d0001` and asserts both the returned revision and file content; the resolver's backing state is then mutated to point at a second checkout (`other_root`, with a changed `pkg/checkout.py`) and revision `cafef00d0002`; the second call asserts the new revision and new content, and asserts the two results' revisions and text both differ. | Same test, replacing the prior weaker version — no new test name needed since this *is* the targeted test. |

### CXT-03 / CXT-04 — explicitly left untouched

- **CXT-03 remains OPEN** (both prior ledger entries unchanged): no persistent tenant/repo-to-checkout-and-revision resolver was added; `LocalSourceInspectionReader` still takes an explicit, caller-supplied resolver function and does nothing to make ephemeral onboarding clones reusable at query time. `repo.symbol`, `repo.references`, `repo.dependencies`, and `repo.tests` remain unimplemented — `tests/routing/test_source_inspection.py::test_symbol_retrieval_is_not_implemented_and_is_not_claimed` (and its sibling tests for references/tests/dependencies) continue to assert these methods do not exist on `LocalSourceInspectionReader`. Source inspection was not wired into any live investigation path in this session; no caller in `src/inquest/` outside of `tests/` and the port's own module invokes `LocalSourceInspectionReader`.
- **CXT-04 remains PARTIAL/OPEN** for its independent-corpus-digest portion: `validate_route_map()`'s corpus-digest check still only runs `if context.corpus_digest and route_map.corpus_digest`; `context.corpus_digest` is still only ever populated by a caller that already has an independent value (none exists today), and no new port, cache, or digest source was introduced to manufacture one. The P1-04 fix changed only the `registry_digest` branch (which does have an independent source: the router's own registry rows) and the propagation of already-known fields; it left the corpus-digest gap exactly as documented in the prior review's resolution notes.
- No fake persistent checkout resolver, fabricated revision authority, or placeholder symbol/reference tool was introduced anywhere in this change set.

## Verification notes

All commands below were executed in this session against the working tree at the time of this review; none are carried over from an earlier, unverified report.

```text
$ uv run python -m pytest tests/routing/test_source_inspection.py -q --no-cov
41 passed in 1.12s

$ uv run python -m pytest tests/routing tests/registry -q --no-cov
220 passed in 1.44s

$ uv run python -m pytest -q --no-cov
1449 passed, 7 skipped, 34 warnings in 27.89s

$ uv run pytest tests/integration -q --no-cov
25 passed, 23 skipped, 14 warnings in 87.83s

$ uv run ruff check .
All checks passed!

$ uv run ruff format --check .
626 files already formatted

$ uv run mypy src/
Success: no issues found in 339 source files
```

The 7 unit-suite skips and 23 integration-suite skips are pre-existing (live-backend-dependent paths with no ES/PG/live-provider backend available in this environment) and unchanged by this remediation; none of them cover `src/inquest/routing/source_inspection.py`, `context_version.py`, or `graph_tools.py`.

One pre-existing, unrelated formatting drift was found and fixed as part of satisfying the `ruff format --check .` gate: `tests/routing/test_graph_availability.py` (introduced by the P2-05 test addition in this same change set, not by an earlier commit) needed `ruff format` applied; it was reformatted and re-verified (9 passed) before the final full-repo format check above.

No check in this list was skipped, estimated, or reported without having actually been run in this session.

## Review conclusion

All six numbered findings (P1-01, P1-02, P1-03, P1-04, P2-05, P2-06) plus the test-quality correction are FIXED, with regression tests demonstrating both the original failure mode and the corrected behavior. One sub-requirement of P1-04 — "mismatched inventory/source revision where independently verifiable" — is recorded as NOT APPLICABLE rather than fabricated, because `RouteMap` carries no `inventory_digest` or per-repo `source_revision` fields to independently validate against; this is documented in code (`context_version.py` module docstring and `validate_route_map` docstring) and in a dedicated test (`test_source_revisions_are_propagated_not_independently_validated`) rather than silently treated as covered.

CXT-03 and the independent-corpus-digest portion of CXT-04 remain explicitly OPEN/PARTIAL in `docs/plans/recommendations.md`, unchanged by this remediation. Source inspection remains unwired to any live investigation path. No fake persistent checkout resolver, fabricated revision authority, independent corpus-digest source, or placeholder symbol/reference tool was introduced.

## Follow-up reassessment at `eca7c9b`

The follow-up adversarial review of this remediation revalidated the six original findings and found three residual defects in the previous disposition. The previous table above remains the historical disposition at the time of the first remediation; the statuses below supersede it for the current working tree.

| Finding | Follow-up status | Corrective change and tests |
|---|---|---|
| P1-01 | **FIXED** | Revalidated unchanged: search totals are exact within the scanned corpus, `CheckoutCorpus.skipped` becomes `corpus_incomplete`/`skipped_file_count`, and incomplete zero-hit searches remain `truncated=True`. Focused coverage remains in `tests/routing/test_source_inspection.py`; `tests/routing tests/registry` passed 243 tests. |
| P1-02 | **FIXED after reopening** | The prior text-mode iterator still allocated a complete physical line before checking the byte budget. `source_inspection.py` now reads fixed 64 KiB binary chunks, bounds the pending physical-line buffer to the response budget plus one chunk, drops an oversized line whole rather than emitting malformed partial UTF-8, validates a separate `max_scan_bytes` budget for deep `start_line` requests, and reports scan-budget exhaustion as `unavailable` with `truncated=True`. Added `test_bounded_line_range_consumes_only_bounded_chunks_for_a_huge_line`, `test_bounded_line_range_reports_scan_budget_for_a_very_large_start_line`, `test_file_range_reports_scan_budget_as_unavailable`, `test_bounded_line_range_never_decodes_a_partial_multibyte_character`, and `test_bounded_line_range_handles_eof_without_a_newline`; updated the byte-consumption spy and invalid-limit coverage. |
| P1-03 | **FIXED after reopening** | The previous regex stopped unquoted values at whitespace and leaked suffixes. `_BARE_VALUE_RE` now consumes internal spaces through end-of-line or a genuine whitespace-then-`#` comment boundary. Adjacent `#` characters remain part of the masked value. The documented policy deliberately over-redacts ambiguous same-line assignments instead of exposing a suffix. Added `test_redact_source_text_masks_the_full_value_not_a_prefix` and `test_redact_source_text_stops_at_a_genuine_inline_comment`; ordinary non-secret lines remain covered by the existing parametrized test. |
| P1-04 | **FIXED after reopening** | `validate_route_map()` now rejects an empty candidate `corpus_digest` whenever `context.corpus_digest` is non-empty, while retaining the explicit `corpus_digest not independently verified` detail when no independent expected digest exists. Added matching, mismatched, missing-candidate, expected-absent/candidate-present, and both-absent tests. `services.py` now takes a frozen `model_copy(update={"route_map_digest": ...})` after validation so the context object's documented field is actually populated on the validated copy; the trace log records inventory digest and source-revision count. Added `test_accepted_route_map_sets_context_version_route_map_digest_on_copy` and `test_context_version_inventory_digest_and_revisions_reach_the_trace_log`. Persisted `RoutingDecision` still does not carry route-map/source-revision provenance; `model.py` now documents that this requires a future schema migration and remains intentionally deferred. |
| P2-05 | **FIXED** | Revalidated unchanged: row-level `paths_total`/`paths_truncated`, aggregate `operation_matches_total`, and aggregate `truncated` all account for per-edge truncation. |
| P2-06 | **FIXED** | Revalidated unchanged: `_build_search_hit()` hashes the exact post-redaction snippet returned. |

### Deferred architecture remains unchanged

**CXT-03 remains OPEN:** there is still no persistent tenant/repository-to-checkout-and-revision resolver; source inspection remains unwired from live investigations; symbol, reference, dependency, and test retrieval remain unimplemented.

**CXT-04 remains PARTIAL/OPEN:** independent corpus-digest validation is still unavailable when no independent expected digest source exists. The new missing-candidate rejection only applies when a real caller supplies an expected digest; it does not manufacture one or treat the route map's own digest as proof.

No fake resolver, independent corpus-digest authority, placeholder retrieval tool, or scratch-endpoint authentication was introduced.

### Follow-up verification

```text
$ uv run python -m pytest tests/routing/test_source_inspection.py -q --no-cov
56 passed in 1.61s

$ uv run python -m pytest tests/routing tests/registry -q --no-cov
243 passed, 1 warning in 1.76s

$ uv run python -m pytest tests/routing/test_source_inspection.py tests/routing/test_context_version.py tests/routing/test_route_map_staleness_integration.py tests/routing/test_graph_availability.py -q --no-cov
83 passed in 1.01s

$ uv run ruff check .
All checks passed!

$ uv run ruff format --check .
627 files already formatted

$ uv run mypy src/
Success: no issues found in 339 source files

$ uv run python -m pytest -q --no-cov
1469 passed, 7 skipped, 34 warnings in 27.88s

$ uv run pytest tests/integration -q --no-cov
23 passed, 23 skipped, 6 warnings, 2 errors in 60.52s
```

The two integration errors were setup failures unrelated to this change: Docker could not create the test network because `all predefined address pools have been fully subnetted` (`tests/integration/conftest.py:186`). This is not reported as a passing integration run; the affected live-stack tests require Docker network cleanup or host configuration before they can be re-run. Local routing, registry, focused tests, unit tests, Ruff, and mypy all passed. No GitHub CI result is claimed.
