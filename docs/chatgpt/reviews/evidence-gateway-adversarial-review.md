# Adversarial Review: Evidence Gateway

**Review date:** 2026-11-30  
**Review basis:** Current `main` branch; Evidence gateway implementation, C04 contract, edge route, related routing consumers, and visible tests  
**Status:** Findings and remediation proposals; no application code changed  
**Review mode:** Static adversarial inspection. Tests were inspected but not executed.

## Executive assessment

The Evidence gateway has a useful foundation: frozen request/result models, explicit provider families, tenant-bearing evidence rows, per-family collection, grant checks in most collectors, bounded result pages, and typed miss concepts. The current contract is not yet safe to treat as a reliable evidence boundary.

The highest-risk issue is that configuration-diff retrieval bypasses the per-key authorization applied to ordinary configuration rows. Other important problems concern inconsistent failure semantics, misleading total counts, and a scope-ordering hint that is not honored by all multi-datasource collectors.

**Recommendation:** Do not expand Evidence consumers until the authorization bypass is fixed and the failure/count contracts are made explicit.

## Findings

### E-01 — Configuration diff bypasses configuration grants — FIXED

**Disposition:** Fixed with per-key `config.read` filtering; covered by C04 fanout tests.

**Evidence**

- `src/inquest/evidence/fanout.py:380-461` — `_collect_config()` checks `config.read` for each entry before returning a row.
- `src/inquest/evidence/fanout.py:593-650` — `retrieve()` calls `_config_diff_for()` after collection whenever CONFIG is in the selected source order.
- `src/inquest/evidence/fanout.py:652-700` — `_config_diff_for()` reads the golden snapshot and computes/returns a diff without calling `GrantPort.check()`.
- `src/inquest/runtime/config_store.py:43-69` — `ConfigFlip` includes key names, value digests, and old/new non-secret values.
- `src/inquest/edge/routes_gateway.py:205-225` — the edge returns the complete `EvidenceResult`, including `config_diff`.

**Attack / failure scenario**

A tenant caller is denied `config.read` for every configuration key. The CONFIG collector correctly returns no configuration rows and an `ungranted` miss. The same request still invokes `_config_diff_for()`; if a golden snapshot exists, the response can include changed key names and old/new non-secret values. The row-level refusal therefore does not protect the diff side channel.

**Required correction**

Apply authorization to the diff independently of row collection. Prefer one of these explicit policies:

1. Require a dedicated `config.diff` capability for the scope and check it before reading or returning any diff; or
2. Filter every flip by the same per-key `config.read` grant used by the row collector, returning only authorized flips.

Do not infer diff permission from CONFIG being selected. If no authorized flips remain, return no diff or a typed authorization limitation; do not return the unfiltered diff.

**Regression tests**

- Deny all config grants while a golden diff contains a non-secret value change: response must contain no diff values or keys.
- Grant one key only: only that key's flip may be returned.
- Exercise the HTTP route, not only the collector, and assert the serialized response cannot leak denied flips.
- Assert secret-shaped keys remain masked after authorization filtering.

### E-02 — Provider failure policy contradicts the gateway port contract — FIXED

**Disposition:** Fixed with typed per-family misses and partial-result preservation; unexpected programming exceptions remain visible.

**Evidence**

- `src/inquest/evidence/fanout.py:1-5` describes concurrent collection with provider failures mapped to misses.
- `src/inquest/evidence/model.py:119-127` describes `retrieve()` as returning rows plus misses and says empty scope is not an error.
- `src/inquest/evidence/fanout.py:525-591` deliberately raises from the ROW collector when diagnostic execution fails or times out.
- `src/inquest/evidence/fanout.py:593-650` uses ordinary `asyncio.gather()`; an exception from one collector propagates out of the whole retrieval.
- The visible fan-out tests explicitly expect ROW grant refusal and exhausted diagnostic retries to raise, while other family failures are expected to become misses.

**Attack / failure scenario**

A request selects several families. Five collectors could return useful rows, but a ROW diagnostic execution failure propagates through `gather()` and fails the entire retrieval. The caller receives none of the successful families' rows. This is materially different from the documented partial-result behavior.

There is also a policy inconsistency: a ROW grant refusal raises, while grant refusals in other families are represented as `ungranted` misses.

**Required correction**

Choose and encode one policy; do not leave it implicit in individual collectors.

- Authorization refusal should have one consistent meaning across families. Prefer a per-family `ungranted` miss, unless the entire request is explicitly defined as all-or-nothing.
- Distinguish provider unavailability from authorization refusal. If diagnostic SQL failure is intentionally fatal, expose a typed gateway-level failure and document that it discards otherwise successful family results.
- If partial success is the desired contract, collect each family into a typed outcome and preserve successful rows while recording the failed family as a miss.
- Map typed gateway failures to deliberate HTTP statuses and error kinds; do not let a provider exception become an accidental generic 500.

Do not broadly catch every exception and label it an empty result. Auth failures, invalid requests, and unexpected programming faults must remain distinguishable.

**Regression tests**

- Mixed success plus one ROW timeout: assert the chosen partial-result or all-or-nothing policy.
- ROW authorization denial and other-family authorization denial: assert consistent semantics.
- Unexpected programming exception: assert it is not disguised as `empty`.
- Verify HTTP status and error kind for every fatal typed failure.

### E-03 — `total` is not demonstrably the total number of matches — FIXED

**Disposition:** Fixed by replacing serialized `total` with `collected_total` and per-family completeness metadata.

**Evidence**

- `src/inquest/evidence/model.py:81-101` defines `EvidenceResult.total` as matches before paging.
- `src/inquest/evidence/fanout.py:593-650` computes `total = len(interleaved)`.
- Individual collectors receive `request.limit`; for example, code and log collection pass that limit to their provider. The gateway then applies its own page ceiling.
- The aggregation uses the number of rows returned by collectors, not a sum of provider-reported totals or explicit per-family `has_more` indicators.

**Attack / failure scenario**

A provider has more matches than the per-family limit. It returns only the first page. The gateway reports the length of the collected rows as `total`, which looks like an exhaustive count even though additional matches may exist. A caller may conclude that the search is complete or that no additional evidence exists.

**Required correction**

Define the count semantics precisely.

- If `total` means all matches, each collector must return an actual provider total or a trustworthy continuation/has-more indicator, and the gateway must aggregate those values without confusing incomparable counts.
- If exact totals are unavailable, rename the field to something honest such as `collected_total` and add an explicit completeness/continuation state.
- Preserve per-family truncation and unknown-total information. A global `truncated` boolean alone is not enough to explain which family is incomplete.
- Keep the page-size ceiling separate from the provider collection budget.

**Regression tests**

- Each provider has more matches than the requested page size.
- One family truncates while the others complete.
- A family has an unknown total.
- Assert that the API never reports a collected-row count as an exact total.

### E-04 — Scope hints are not consistently applied to multi-datasource collection — FIXED

**Disposition:** Fixed by applying shared hint ordering to diagnostic ROW sources; grant admission remains independent.

**Evidence**

- `src/inquest/evidence/model.py:62-79` describes `scope_hints` as the preference order for fan-out.
- `src/inquest/evidence/fanout.py:210-230` defines `order_hinted_sources()` to put hinted datasource IDs first.
- `src/inquest/evidence/fanout.py` applies that helper in the catalog collector.
- `src/inquest/evidence/fanout.py:525-591` filters ROW diagnostic sources but retains configured order rather than applying the hint ordering.

**Attack / failure scenario**

The router ranks a datasource as the most relevant candidate, but diagnostic ROW collection visits sources in configured order. Under a shared time budget, a low-priority source can consume the available time before the most relevant source is examined.

**Required correction**

Apply one shared datasource-order policy to every collector that visits multiple datasource references, including diagnostic ROW collection. Hints must remain advisory: they may reorder work but must not bypass grants or narrow the authorized source set. Define stable tie-breaking for equal hint ranks and retain configured order for unhinted sources.

**Regression tests**

- Hints reorder both catalog and diagnostic sources identically.
- Unknown hint IDs are ignored.
- Duplicate hints do not duplicate work.
- Grants still gate every datasource regardless of rank.
- Equal ranks have deterministic ordering.

### E-05 — Miss and limitation vocabularies are documented as closed but modeled as strings — FIXED

**Disposition:** Fixed with closed reason/limitation enums and separate grant detail.

**Evidence**

- `src/inquest/evidence/model.py:44-59` documents a closed miss vocabulary but declares `MissedSource.reason` as an unrestricted string.
- `src/inquest/evidence/model.py:81-101` similarly documents a closed `limitation_code` vocabulary while declaring it as an unrestricted string.
- `src/inquest/evidence/fanout.py:111-125` maps several failures to reason strings, including values sourced from exception kinds.

**Attack / failure scenario**

A new collector or adapter introduces a miss reason with a spelling or semantic meaning that downstream code does not understand. Validation accepts it, and a classifier may treat an infrastructure failure as ordinary absence.

**Required correction**

Use a closed enum or discriminated result model for stable machine-readable reason codes. Represent variable detail separately, for example `reason_code="ungranted"` plus a closed grant-reason field. Keep human-readable diagnostics out of the machine vocabulary.

Treat `partial` as a limitation on returned rows, not as an absence. Keep `empty`, `unconfigured`, `ungranted`, `timeout`, `rate_limited`, `auth_failed`, and `unavailable` semantically distinct.

**Regression tests**

- Unknown reason codes fail validation.
- Every supported code has a downstream mapping.
- Partial rows retain their limitation while remaining available to consumers.
- Provider failure is never normalized to empty.

### E-06 — Evidence snippets rely on adapter-specific secrecy guarantees — FIXED

**Disposition:** Fixed with final EvidenceRow redaction and bounded snippet sanitization across gateway implementations.

**Evidence**

- `src/inquest/evidence/model.py:25-42` describes `snippet` as human-readable and never secret, but the model itself accepts arbitrary text.
- Configuration collection relies on the config snapshot pipeline's redaction; other families place provider-returned snippets/messages into `EvidenceRow` directly.

**Risk**

The Evidence envelope is the shared boundary consumed by reasoning and edge callers. Its safety currently depends on every upstream provider remembering and correctly implementing its own redaction rules. A log or code excerpt can contain credentials or personal data even when the config-specific collector is safe.

**Required correction**

Define a common evidence sensitivity/redaction policy at the provider boundary. Keep source-specific redaction where needed, but enforce a final shared scrub/size ceiling before a snippet enters the common envelope. Do not claim that every snippet is secret-free unless the boundary enforces that claim.

**Regression tests**

- Secret-shaped values in code, log, config, and diagnostic snippets.
- Oversized snippets.
- Assert redaction occurs before serialization, logging, and LLM/context compilation.

## Interface and design corrections

The target boundary should make four independent facts explicit:

1. **Authorization:** whether the caller may read this source/key.
2. **Collection outcome:** empty, complete, partial, unavailable, or refused.
3. **Completeness:** exact total, lower bound, unknown total, and continuation/truncation.
4. **Evidence content:** a qualified reference and a redacted bounded excerpt.

Avoid collapsing these into one `misses` list or one boolean. The shared request/result envelopes should remain frozen Pydantic models with closed vocabularies, consistent with `AGENTS.md`.

A useful collection shape is a per-family result containing rows, a typed outcome, completeness metadata, and a typed error only when the gateway contract explicitly declares the failure fatal. The final gateway result can then aggregate these without losing which family was incomplete.

## Test coverage gaps to close

| Area | Required adversarial coverage |
|---|---|
| Authorization | Config diff denied, partially granted, and allowed; exercise edge serialization |
| Partial failure | One family fails while others succeed; ROW refusal and timeout policy |
| Completeness | Provider totals, per-family truncation, unknown totals, global page ceiling |
| Scope ordering | Hints applied to every multi-source collector without narrowing authorization |
| Contract validation | Unknown miss codes, malformed limitations, invalid scores |
| Sensitive content | Secret-shaped snippets from every source family |
| Determinism | Stable interleave order and stable tie-breaking under equal ranks |

## Review boundaries and remaining verification

This review inspected the Evidence models, in-memory and fanned-out gateways, selector, C04 component contract, gateway edge route, configuration snapshot/diff model, and visible fan-out tests. It did not execute the test suite or a live provider integration.

Before changing an affected seam, trace all callers/readers/writers, the relevant tests and doubles, and any persistence or migration dependency. C04 currently declares no owned tables; do not introduce a new persistence model merely to fix these contract defects.

## Priority order

1. **P1:** Close the configuration-diff authorization bypass.
2. **P1:** Decide and encode fatal-versus-partial provider failure semantics.
3. **P1:** Correct total/completeness semantics.
4. **P2:** Apply scope ordering consistently.
5. **P2:** Enforce closed miss/limitation vocabularies.
6. **P2:** Enforce a common evidence redaction and size policy.
