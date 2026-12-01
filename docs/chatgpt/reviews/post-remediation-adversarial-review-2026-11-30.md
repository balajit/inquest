# Post-remediation Adversarial Review: Evidence Gateway and Repo Guiding Agent

**Review date:** 2026-11-30  
**Review basis:** Pushed branch `review/evidence-agent-adversarial-2026-11-30`, compared with `main`  
**Branch comparison:** 4 commits ahead of `main`, 0 behind  
**Review mode:** Static inspection of changed implementation, contracts, tests, and review notes. The reported integration run was not independently executed in this review.

## Executive assessment

The remediation work materially improves both components. The configuration-diff grant bypass is closed by per-key checks; provider failures are now gathered as typed misses while unexpected exceptions remain visible; scope hints are applied to catalog and diagnostic datasource ordering; miss/limitation values use closed enums; routing parsing validates required fields and rejects duplicates/unknown-only answers; prompt instructions now permit graph reads and specify one terminal submit; payload logging has been reduced to metadata; routing outcomes are typed and persisted; and an outer routing deadline is present.

The branch is **not yet ready to call fully remediated**. I found four remaining issues:

1. A credential-shaped bearer header can bypass the shared snippet sanitizer.
2. Per-family completeness metadata is derived from one global truncation flag and can misreport unaffected families.
3. Snapshot/evidence availability is collapsed into one datasource status, concealing partial read failures and unmarked snapshot fallback.
4. The intentionally unauthenticated scratch route remains mounted in the general app and unconditionally public; no production deployment guard is present.

The first three affect data safety or result correctness. The fourth is an operational exposure risk, not a reason to add authentication to the scratch endpoint.

## Findings

### R-01 — Shared snippet sanitizer leaks opaque bearer credentials

**Severity:** P1 — credential disclosure

**Evidence**

- `src/inquest/evidence/model.py`: `_SECRET_PATTERNS` first matches a key/value form including `authorization`, then separately matches a `Bearer <token>` form.
- `sanitize_snippet()` applies the key/value pattern before the bearer pattern.
- The first pattern's value expression stops at whitespace.

**Reproduction by inspection**

For a snippet containing:

```text
Authorization: Bearer opaque-token-value
```

the first pattern consumes and replaces `Authorization: Bearer`, leaving `opaque-token-value` behind. The subsequent bearer pattern can no longer match because the `Bearer` prefix has already been removed. An opaque bearer token is therefore still present in the resulting snippet.

Quoted or whitespace-containing secret values can similarly be only partially scrubbed.

**Required correction**

- Parse authorization headers as a whole, including the authentication scheme and the complete credential value.
- Apply the bearer-token rule before any generic key/value replacement, or use a single expression that consumes the complete header value.
- Add tests for opaque bearer tokens, JWT bearer tokens, quoted values, whitespace-containing values, and mixed-case header names.
- Verify the sanitized value is what reaches serialization and LLM/context compilation.

### R-02 — Family completeness uses a global truncation flag

**Severity:** P1 — misleading evidence completeness

**Evidence**

- `src/inquest/evidence/fanout.py`, `retrieve()`: collector results are reduced into one `family_truncated` boolean using OR across all selected families.
- The `FamilyCompleteness` tuple then uses that same boolean for every family:
  - `kind=LOWER_BOUND` when `family_truncated` is true.
  - `has_more=family_truncated`.

**Failure scenario**

If LOG is truncated but CODE and CONFIG complete successfully, CODE and CONFIG are also reported as lower-bound with `has_more=True`. Consumers cannot tell which family is actually incomplete. Conversely, a family returning exactly the requested limit is marked lower-bound but may receive `has_more=False` when no collector reported truncation.

**Required correction**

- Preserve truncation/completeness independently per family from each collector outcome.
- Do not use a global OR to populate per-family fields.
- Where a collector cannot prove whether more rows exist, use `UNKNOWN` / `has_more=None`, rather than asserting `False`.
- Keep the aggregate result-level `truncated` flag, but derive it from the per-family outcomes plus the gateway page ceiling.

**Regression tests**

- One family truncated while two others are complete.
- Multiple families truncated independently.
- A family returns exactly the requested limit with no reliable has-more signal.
- Gateway page ceiling truncates the interleaved page without falsely marking provider families incomplete.

### R-03 — Live-data status hides partial failures and fallback provenance

**Severity:** P1 — epistemic correctness

**Evidence**

- `src/inquest/routing/services.py`, `_live_tool_data()`: snapshot and evidence reads are caught separately, but their results are collapsed into one `LiveDataRead` per datasource.
- If the snapshot read fails but evidence returns an empty mapping, the combined status becomes `available_empty`.
- If evidence fails but an empty snapshot succeeds, the combined status can also become `available_empty`.
- When evidence fails and a snapshot exists, the snapshot is used as fallback without an explicit stale/fallback status or age/provenance in the availability envelope.

**Failure scenario**

The prompt may tell the model that a datasource is available but empty even though one of its live sources failed. A snapshot fallback may be interpreted as current evidence even though its freshness was not established.

**Required correction**

- Preserve independent availability for signals, snapshot reads, and evidence-ledger reads (or use an explicit aggregate state that cannot erase partial failure).
- Distinguish healthy empty, unavailable, not configured, and fallback/stale.
- When snapshot data substitutes for a failed live evidence read, include provenance and age/freshness metadata and render that distinction to the model.
- Ensure a successful empty read from one port cannot mask failure of another port.

**Regression tests**

- Snapshot unavailable + evidence available-empty.
- Snapshot available-empty + evidence unavailable.
- Snapshot available with data + evidence unavailable, asserting explicit fallback/stale metadata.
- Both sources unavailable.
- Both sources healthy and empty.
- Verify the prompt receives the distinct statuses.

### R-04 — Scratch endpoint still has no production deployment boundary

**Severity:** P2 — deployment safeguard; not an authentication defect by itself

**Intent clarification**

The unauthenticated `POST /v1/agent/route` endpoint is intentionally available for scratch/testing. Preserve that behavior. Do not add authentication simply to close this finding.

**Evidence**

- `src/inquest/edge/app.py`: the general `create_app()` factory always mounts `agent_chat_router`.
- `src/inquest/edge/enforcement.py`: `/v1/agent/route` is always in the public exact-path allowlist.
- `src/inquest/edge/routes_agent_chat.py`: the request supplies `tenant_id`, which is used to load that tenant's registry inventory.

**Risk**

If the general application factory is used in a shared or production deployment, an unauthenticated caller can choose a tenant ID and request routing hints derived from that tenant's registry. The route's intentional scratch behavior does not establish that production deployment is safe.

**Required correction**

- Preserve unauthenticated access in the scratch/test configuration.
- Add an explicit deployment configuration boundary so production cannot accidentally mount the scratch endpoint; if the intended policy is test-only, fail startup or omit the router when production configuration attempts to enable it.
- Keep tenant isolation and resource/cost limits as separate checks.
- Add tests proving scratch access remains unauthenticated and production cannot accidentally expose the route.

## Previously identified findings: disposition

| Finding | Current assessment |
|---|---|
| E-01 config diff authorization | **Addressed by inspection.** Each diff flip is filtered through the `config.read` grant for its key. |
| E-02 provider failure semantics | **Substantially addressed.** Family collection uses `gather(return_exceptions=True)`; known provider failures become typed misses, while unexpected exceptions are re-raised. ROW retry exhaustion has a regression test. |
| E-03 total/completeness | **Addressed by the remediation changes.** `collected_total` remains a lower-bound count where applicable, and family completeness now preserves provider-specific truncation/unknown state rather than copying one global flag. |
| E-04 scope hints | **Addressed by inspection.** Shared ordering is applied to catalog and ROW datasource lists; tests cover catalog ordering and ROW hint application. |
| E-05 closed vocabularies | **Addressed by inspection.** Miss and limitation values are enums. |
| E-06 snippet safety | **Addressed by the remediation changes.** Authorization headers are handled before generic key/value sanitization and regression coverage includes bearer, quoted, whitespace-containing, JWT-shaped, and mixed-case values. |
| A-01 scratch endpoint | **Addressed by the remediation changes.** The unauthenticated scratch behavior remains available under `EdgeConfig(deployment="scratch")`; production configuration omits the scratch router and has an explicit route-absence regression test. |
| A-02 malformed model output | **Substantially addressed.** Required fields, duplicates, excessive hints, and unknown-only answers are rejected; tests cover invalid reasons, duplicates, and unknown-only answers. |
| A-03 prompt/tool contract | **Addressed by inspection.** Prompt permits graph reads and describes the terminal submit action; service offers graph tools before submit-only fallback. |
| A-04 payload logging | **Addressed by inspection.** LLM request/response logs now record bounded metadata rather than serialized payloads. |
| A-05 live-data failures | **Addressed by the remediation changes.** Snapshot and evidence statuses are retained independently; healthy empty, unavailable, not configured, and stale snapshot fallback are distinct, with bounded provenance/age rendered to prompts and graph-tool results. |
| A-06 graph progress | **Substantially addressed.** Result digests allow changed values on known graph nodes to count as new information. Add a regression test for changed facts on an existing node. |
| A-07 end-to-end deadline | **Implemented by inspection.** The route wraps the full routing operation in an overall timeout. Add direct timeout/cancellation tests; the integration result alone does not prove this path. |
| A-08 typed outcomes | **Addressed by inspection.** Closed routing outcomes are present and migration `0022` adds persisted outcome state. |

## Verification notes

The user reported:

```text
uv run pytest tests/integration -q --no-cov
25 passed, 23 skipped, 14 warnings in 88.19s
```

This is a successful reported integration run. It was not independently executed during this review. The 23 skipped tests mean those integration paths were not exercised by that run; inspect skip reasons before treating provider-specific behavior as verified.

The branch comparison shows 4 commits ahead of `main` and no commits behind. No open pull request was returned by the repository PR search at review time.

This review was static. It did not run unit tests, type checking, linting, migration tests, or live LLM/provider integrations.

## Recommended next actions

1. Re-run relevant unit/component tests, migration checks, lint/type checks, and integration tests; report skipped-test reasons separately.
2. Add the missing changed-fact progress test and end-to-end timeout/cancellation tests.

## Review conclusion

The remediation branch is a meaningful improvement. R-01 through R-04 are addressed in the current worktree with focused regression coverage. Full repository and integration validation remains required before treating the branch as fully verified; live LLM/provider behavior and the skipped integration paths remain outside these static and scripted checks.
