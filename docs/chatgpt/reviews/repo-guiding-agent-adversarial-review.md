# Adversarial Review: Repo Guiding Agent

**Review date:** 2026-11-30  
**Review basis:** Current `main` branch; RepoGuidingAgent, routing prompt/models/tools, edge agent route, authentication middleware, app factory, and visible routing tests  
**Status:** Findings and remediation proposals; no application code changed  
**Review mode:** Static adversarial inspection. Tests were inspected but not executed.

## Executive assessment

The RepoGuidingAgent has a sensible shape: a deterministic ranker, an optional LLM judge, a bounded number of turns, read-only graph tools, and a closed inventory of allowed repository roots. The implementation still has correctness and deployment-boundary defects that can produce unsafe exposure, runtime exceptions on malformed model output, misleading blind routes, and loss of useful evidence.

**Recommendation:** Preserve the unauthenticated route for scratch testing, but make its deployment boundary explicit before release. Then harden model-output parsing, reconcile the prompt/tool contract, remove payload logging, and make live-data availability explicit.

## Findings

### A-01 — Scratch endpoint lacks an explicit deployment boundary

**Severity:** P2 — operational safeguard, not an authorization defect by itself

**Evidence**

- `src/inquest/edge/routes_agent_chat.py:1-5` explicitly describes the route as test-only and unauthenticated.
- `src/inquest/edge/routes_agent_chat.py:70-105` exposes `POST /v1/agent/route`; the caller supplies `tenant_id` in the request body and the handler returns ranked hints.
- `src/inquest/edge/app.py:17-19, 61-64` imports and mounts the agent router in the general `create_app()` factory.
- `src/inquest/edge/enforcement.py:30-50` places `/v1/agent/route` in the always-public exact-path allowlist.
- `src/inquest/edge/enforcement.py:132-143` bypasses session loading for every allowlisted path by design.
- `components/c12-edge/README.md` says chat surfaces are deferred, while the app factory still mounts this agent surface.

**Intent and questions**

The endpoint is intentionally unauthenticated and available for scratch testing. That behavior is acceptable in a development/scratch environment. The operational questions are:

- Is the endpoint restricted to development/scratch environments?
- Can it accidentally be exposed in production?
- Can arbitrary tenant IDs be used to inspect other tenants' captured data?
- Are resource limits present to prevent uncontrolled LLM calls?

**Required correction**

Preserve `/v1/agent/route` and its unauthenticated behavior in scratch environments. Add an explicit environment/configuration guard and fail startup if the scratch endpoint is enabled in a production deployment.

Tenant isolation and resource limits remain separate considerations. The route's existing tenant filtering and bounded routing/LLM behavior must be reviewed independently; they are not replaced by the deployment guard.

An intentionally public development endpoint is acceptable. Accidentally deploying that endpoint into production is the risk worth addressing. Do not add authentication solely to an endpoint whose purpose is unauthenticated scratch testing.

**Regression tests**

- Scratch configuration makes `/v1/agent/route` available without authentication.
- Production configuration rejects startup when the scratch endpoint is enabled.
- The deployment guard does not change scratch route behavior.
- Tenant isolation and LLM/resource-budget behavior have separate regression coverage.

### A-02 — Malformed LLM output can raise Pydantic validation errors instead of failing closed — FIXED

**Disposition:** Fixed with strict total parsing and typed `unparseable` outcomes; routing regression tests pass.

**Evidence**

- `src/inquest/routing/services.py:83-112` parses text output in `_parse_hints()`.
- `src/inquest/routing/services.py:115-155` parses submit-tool arguments in `_parse_tool_calls()`.
- Both parsers default a missing reason to an empty string and pass it to `RepoHint`.
- `src/inquest/routing/model.py` defines `RepoHint.reason` with `min_length=1`.
- The parser catches JSON decoding errors but does not catch Pydantic `ValidationError`.

**Attack / failure scenario**

The model returns a known repository root but omits `reason`, supplies an empty reason, or supplies a non-string reason. The parser constructs `RepoHint(reason="")`; Pydantic raises. The exception escapes the parser and the route fails instead of following the documented unparseable-answer path.

The parsers also accept duplicate repository roots. The tool-call parser reads only the first tool call, so additional calls in the same completion are silently ignored.

**Required correction**

Parse into a strict intermediate schema before constructing domain models.

- Require a non-empty bounded string for `repo_root` and `reason`.
- Reject malformed item shapes and non-string fields.
- Catch validation failures at the model-output boundary and convert them into a typed `unparseable` outcome.
- Reject or deterministically deduplicate repeated roots.
- Require exactly one terminal submit call and reject mixed submit/graph calls in the same completion.
- Keep unknown repository roots distinct from malformed output; record a bounded refusal reason rather than silently treating an all-unknown answer as a valid empty ranking.

**Regression tests**

- Missing, empty, null, and non-string reason.
- Missing/empty/non-string repository root.
- Duplicate roots.
- More than the allowed number of hints.
- Unknown roots, including an answer containing only unknown roots.
- Submit call plus extra graph call in the same completion.
- Malformed tool arguments never cause an uncaught validation exception.

### A-03 — System prompt contradicts the tools offered to the model — FIXED

**Disposition:** Fixed by documenting the graph-assisted contract and terminal submit behavior in the prompt; routing tests pass.

**Evidence**

- `src/inquest/routing/prompt.py:11-16` tells the model: “Call submit_repo_ranking only.”
- `src/inquest/routing/services.py:274-340` offers the full graph tool set while graph access is enabled.
- `src/inquest/routing/services.py:341-470` contains a multi-turn graph-tool execution loop and expects the model to inspect tool results before submitting a ranking.
- The visible routing tests script graph-tool calls, but scripted completions do not prove that a real model can reconcile the contradictory instruction.

**Failure scenario**

The model follows the system instruction and submits immediately without using the graph tools. The application pays for and maintains graph-tool integration, route-map data, signals, and evidence enrichment, but the model is explicitly instructed not to use those tools. Conversely, if the model uses graph tools, it is disobeying the system prompt.

**Required correction**

Choose one coherent contract:

- If the agent is inventory-only, offer only `SUBMIT_TOOL` and remove the unused graph loop and related dependencies from this path; or
- If the agent is graph-assisted, update the system prompt to explain which read-only graph tools are available, when to use them, how to interpret unavailable/empty results, and that `submit_repo_ranking` is the only terminal action.

Add prompt/tool contract tests that assert the tool names and instructions agree. Do not rely on model behavior to resolve contradictory instructions.

### A-04 — Full prompts and model completions are written to debug logs — FIXED

**Disposition:** Fixed by logging bounded routing metadata instead of payload serialization; logging tests pass.

**Evidence**

- `src/inquest/routing/services.py:341-360` logs serialized messages and tool definitions in the LLM request debug record.
- `src/inquest/routing/services.py:361-370` logs the serialized completion payload.
- The messages include the request query, tenant identifier, repository inventory descriptions, and prior graph-tool results.
- `AGENTS.md` prohibits logging raw query text and full payloads.

**Attack / failure scenario**

A deployment with DEBUG logging enabled writes investigation questions, curated inventory data, and graph results into the log pipeline. These values may contain sensitive operational details. The code's use of DEBUG does not make full-payload logging compliant with the repository's explicit logging contract.

**Required correction**

Remove full request/response serialization from logs. Log bounded metadata only: tenant/investigation correlation identifiers where permitted, turn number, model identifier, tool names, payload character/token counts, result counts, and a digest. If a local diagnostic dump is needed, keep it in an explicitly operator-controlled, access-restricted diagnostic facility outside normal application logs, with redaction and an explicit opt-in.

**Regression tests**

Extend the logging contract tests to prove that query text, inventory descriptions, tool arguments/results, and completion text never appear in captured logs at DEBUG or higher.

### A-05 — Live-data read failures collapse into empty maps and are fetched serially — FIXED

**Disposition:** Fixed with typed availability states and bounded concurrent reads; live providers were not exercised in this run.

**Evidence**

- `src/inquest/routing/services.py:214-272` implements `_live_tool_data()`.
- Signal read failures are caught and replaced with `{}`.
- Snapshot failures are caught and replaced with `None`.
- Evidence failures are caught; if there is no snapshot fallback, no entry is added to the evidence map.
- Datasource reads are performed in a sequential loop, awaiting snapshot and evidence reads one datasource at a time.
- The method's docstring says misses should be explicit and unavailable, but the returned shapes do not carry a typed availability state.

**Failure scenario**

A live signal/evidence backend is unavailable. The agent receives an empty map and can interpret it as “no signal/no evidence,” even though the actual state is “could not read.” Separately, one slow datasource delays all later datasource reads and the LLM route, because the reads are serial and have no visible per-read or total deadline in this method.

**Required correction**

Represent live-data state explicitly. For each source/datasource, distinguish at least `available_with_data`, `available_empty`, `unavailable`, and `not_configured`. Do not encode an infrastructure miss as an empty map.

Fetch independent datasource reads concurrently with a bounded semaphore and a single end-to-end deadline. Preserve a stale snapshot only when its provenance and age are known; mark it as fallback/stale rather than silently treating it as current. Graph tools and the prompt must render unavailable differently from empty.

**Regression tests**

- Signal store unavailable versus healthy store with no signals.
- Snapshot unavailable versus no snapshot.
- Evidence ledger unavailable with and without a usable snapshot fallback.
- One datasource slow while others are fast; assert bounded total latency and that fast results survive.
- Ensure the model cannot interpret infrastructure failure as proven absence.

### A-06 — Graph early-stop detection ignores most new information — FIXED

**Disposition:** Fixed with canonical tool-result progress digests; routing regression tests pass.

**Evidence**

- `src/inquest/routing/services.py:155-190` extracts only repository/service/peer identifiers and consumer-provider edges from tool results.
- `src/inquest/routing/services.py:439-457` disables graph tools when those extracted sets contain no new identifiers or edges.
- The graph tool set includes data such as datasource signals and table activity/evidence, whose values can change without introducing a new repository or graph edge.

**Failure scenario**

A first tool call returns a repository. A later tool call returns new table counts, a verification state, or activity information for that same repository/datasource. Because no new repository or edge identifier appears, the agent disables graph tools even though the later result contains new information relevant to ranking.

**Required correction**

Use progress semantics appropriate to the tool result, not only newly observed graph identifiers. Options include a canonical result digest per tool/query, typed fact keys, or repeated-call detection. A repeated identical call can be stopped safely; a new result containing new signal/evidence values must remain usable.

Keep the hard turn cap as the final bound. Do not use a lossy shallow parser as the primary progress detector.

**Regression tests**

- Same repo, new table activity.
- Same repo, changed datasource verification.
- Same graph edge, new evidence values.
- Exact repeated tool call/result.
- Tool result with no parseable JSON.
- Assert that only true no-progress cases disable graph reads.

### A-07 — The LLM turn cap is not an end-to-end time budget — FIXED

**Disposition:** Fixed with an end-to-end routing deadline and cancellation handling; live provider behavior remains unexercised.

**Evidence**

- `src/inquest/routing/services.py:47-51` defines a turn-count cap.
- `src/inquest/routing/services.py:361-370` awaits `self._llm.complete()` without a visible timeout/deadline at this boundary.
- `_live_tool_data()` also has no visible total deadline and currently performs sequential reads.

**Failure scenario**

A provider call stalls. A five-turn cap does not bound the wall-clock time of an individual call, nor does it bound the time spent collecting live data before the first LLM turn.

**Required correction**

Pass a monotonic end-to-end deadline through the route. Apply bounded per-read and per-completion timeouts derived from remaining budget. Return a typed outcome for timeout and preserve any useful deterministic result only under an explicit fallback policy.

**Regression tests**

- LLM completion hangs.
- One live-data port hangs.
- Multiple slow ports exhaust the total deadline.
- Cancellation during live-data reads and during LLM completion.
- Confirm no unbounded background work is left running after timeout.

### A-08 — Empty hints conflate distinct outcomes — FIXED

**Disposition:** Fixed with closed `RoutingOutcome` and persisted outcome migration `0022`.

**Evidence**

- `src/inquest/routing/model.py` defines an empty `hints` tuple as “route blind.”
- `src/inquest/routing/services.py` returns empty hints for unparseable model output, Google provider tool-parity refusal, exhausted turn budget, and a valid answer with no matching repository.
- The result has strategy/model/digest but no typed outcome or limitation reason.

**Failure scenario**

A caller cannot distinguish “no repository matches” from “model output was malformed,” “tool use was unsupported,” or “the agent ran out of turns.” A downstream workflow may treat all of these as a legitimate no-scope answer and proceed without the intended evidence sources.

**Required correction**

Add a closed outcome vocabulary such as `ranked`, `no_match`, `unparseable`, `unsupported_provider`, `budget_exhausted`, and `unavailable`. Keep `hints=()` as the data shape if useful, but require consumers to inspect the outcome before deciding whether to route blind, retry, or fail.

Where deterministic ranking is an acceptable fallback, invoke it explicitly and mark the strategy/outcome accordingly. Do not silently label an unsupported LLM path as a valid no-match.

**Regression tests**

Assert a distinct outcome for each empty-hints cause and assert downstream routing behavior for each one.

## Interface and design corrections

The agent should have a single, explicit state transition:

1. Load a tenant-authorized inventory snapshot.
2. Load live signals/evidence with explicit availability metadata and a bounded deadline.
3. Build a prompt whose instructions match the offered tools.
4. Execute only bounded, read-only graph calls.
5. Validate one terminal ranking against the exact inventory snapshot.
6. Return a typed outcome, ranking, reason codes, model metadata, and inventory digest.

The output parser should be a strict boundary: model output is untrusted input, even when it arrives through a tool-call schema. No Pydantic validation exception should escape as an accidental server fault.

The deterministic ranker remains a useful fallback, but fallback behavior must be an explicit policy and must be visible in the result.

## Test coverage gaps to close

| Area | Required adversarial coverage |
|---|---|
| Deployment boundary | Route absent from production; authentication and cross-tenant tests if productized |
| Model output | Missing/empty/wrong-type fields, duplicate roots, unknown roots, mixed tool calls |
| Prompt/tool contract | System prompt and offered tool names agree |
| Logging | No raw query, inventory text, tool arguments/results, or completion payload in logs |
| Live data | Empty versus unavailable; bounded concurrent reads; stale fallback marking |
| Tool progress | New values for known nodes do not trigger premature stop |
| Deadlines | Stalled provider, stalled LLM, cancellation, end-to-end budget |
| Result semantics | No-match versus malformed, unavailable, unsupported, and budget-exhausted outcomes |

## Review boundaries and remaining verification

This review inspected the RepoGuidingAgent service and parser, routing models/ranker/prompt/tools, live evidence join, edge test route, app factory, authentication middleware, component README, and visible tests. It did not execute the test suite or a live LLM/provider integration.

Before changing any affected seam, trace all callers/readers/writers, the relevant tests and doubles, and the persistence dependencies. A-01 is resolved by an explicit deployment guard: scratch configuration preserves the unauthenticated route, while production configuration must reject enabling it.

## Priority order

1. **P2:** Add an explicit scratch-environment guard and fail production startup when the unauthenticated agent route is enabled.
2. **P1:** Make LLM output parsing total and fail-closed.
3. **P1:** Reconcile system prompt and offered graph tools.
4. **P1:** Remove full-payload logging.
5. **P1:** Make live-data failures explicit and bound concurrent reads.
6. **P2:** Correct graph progress detection.
7. **P2:** Add an end-to-end deadline.
8. **P2:** Distinguish empty/no-match from failure and budget outcomes.
