# Adversarial Review: Agent Repository and Source-Code Context

**Review date:** 2026-12-01  
**Reviewed revision:** `98cb2b7341efbd3ce3f8977d7b8558e7628e61eb`  
**Review scope:** How repository metadata, cached topology, and live evidence are passed to the RepoGuidingAgent, and what is missing for accurate source-code-level reasoning.  
**Review mode:** Static inspection of the exact revision. Unit, integration, lint, formatting, and type-check results were reported by the operator but were not independently executed for this review.

## Executive assessment

The current agent has a useful, bounded repository-routing context: a frozen inventory projection, curated responsibilities/workflows, ownership nouns, exposed paths, selected live datasource signals, and read-only graph tools. This is a sound starting point for selecting repositories without sending whole repositories into every prompt.

It is not yet a source-code-understanding interface. The model cannot search source, retrieve files or symbols, follow callers/references, or inspect tests through the currently registered tools. In addition, some graph reads turn a missing route-map artifact into a successful empty result, and the evidence adapter can erase failures before the routing layer can classify availability. Repository and route-map provenance are represented but are not checked together at the point the cached map is used.

The recommended design is a two-stage context architecture:

1. Keep the current router as the repository-selection layer, with a compact, versioned manifest.
2. Add a separate source-inspection port with bounded search, file, symbol, reference, dependency, and test retrieval tools. Pin every retrieval to a source revision and return provenance with each result.

Do not solve source context by injecting entire repositories into the initial prompt. Use query-aware retrieval and explicit availability/completeness envelopes.

## Findings

### CXT-01 — P1: Missing route-map artifacts are represented as successful empty graph results

**Affected code**

- `src/inquest/routing/graph_tools.py:87-108` — `services_list()` returns `{"services": [], "truncated": false, "total": 0}` when `route_map is None`.
- `src/inquest/routing/graph_tools.py:111-133` — `routes_by_path()` returns an empty successful result when the map is absent.
- `src/inquest/routing/graph_tools.py:136-158` — `routes_neighbors()` returns an empty successful result when the map is absent.
- `src/inquest/routing/tools.py:171-188` — the dispatcher passes the optional route map directly into those functions.
- `src/inquest/routing/services.py:468-478` — a cache miss, cache fault, or absent cache result leaves `route_map` as `None`.

**Problem**

The system prompt distinguishes a successful empty read from an unavailable read (`src/inquest/routing/prompt.py:10-17`). The graph functions above do not preserve that distinction. When the route map is missing, the model receives the same shape it would receive if the map had been read successfully and contained no nodes or edges.

This can cause the model to rule out a service or dependency based on an artifact that was never available.

**Required remediation**

- Introduce a closed, frozen graph-read result envelope with an explicit status such as `available_with_data`, `available_empty`, `unavailable`, `not_configured`, and `truncated`.
- Keep payload rows separate from availability. A missing route map must produce `unavailable` or `not_configured`, never a successful empty collection.
- Include the route-map digest and its source provenance when a map is present.
- Preserve existing row caps and explicit truncation metadata.
- Update tool descriptions and prompt instructions to explain the envelope; do not make the model infer status from row count.

**Regression-test criteria**

1. `services.list`, `routes.by_path`, and `routes.neighbors` return an unavailable/not-configured status when the route map is `None`.
2. The same tools return `available_empty` when a real, successfully loaded route map contains no matching rows.
3. A populated route map returns `available_with_data` and retains existing result fields.
4. Truncated results retain both the status and exact total/truncation semantics.
5. Dispatcher tests prove the status survives JSON serialization and reaches the tool-result message unchanged.
6. A prompt/tool-contract test proves the model is explicitly instructed not to interpret unavailable as no match.

### CXT-02 — P1: The evidence adapter erases snapshot and failure-ledger errors

**Affected code**

- `src/inquest/routing/evidence.py:195-201` — `TableEvidencePort.evidence_for()` returns a mapping and documents an empty map on miss or fault.
- `src/inquest/routing/evidence.py:204-239` — `DbTableEvidenceReader.evidence_for()` catches snapshot exceptions and returns `{}`; a missing snapshot also returns `{}`.
- `src/inquest/routing/evidence.py:240-250` — failure-ledger exceptions are converted to an empty failure tuple.
- `src/inquest/routing/evidence.py:251-265` — evidence is then joined and returned without a marker that the ledger read failed.
- `src/inquest/routing/services.py:314-335` — `_live_tool_data()` treats a returned empty mapping as `available_empty`; only an exception crossing the port becomes `unavailable`.

**Problem**

The routing layer's separate snapshot/evidence availability tracking is a useful improvement, but it cannot recover failures that the production evidence adapter has already swallowed.

Two cases remain ambiguous:

- A snapshot miss or snapshot read failure inside `DbTableEvidenceReader` is returned as an empty mapping. A caller cannot distinguish no snapshot from a successfully joined snapshot with no evidence.
- A failure-ledger read failure becomes `failures = ()`. The joined evidence may look complete even though unresolved failure metadata was not available.

This is a completeness/provenance problem, not merely an exception-handling problem. Returning partial data can be useful, but the partial nature must be explicit.

**Required remediation**

- Replace the mapping-only evidence port result with a frozen typed result, for example `TableEvidenceRead`, containing the rows plus separate snapshot and ledger read statuses.
- Distinguish successful empty, no snapshot, snapshot unavailable, ledger unavailable, and joined-but-partial evidence.
- Preserve usable snapshot rows when the ledger fails, but mark the result partial and expose the ledger miss reason.
- Do not infer completeness from `bool(mapping)`.
- Carry source age/provenance through the evidence result and into the routing prompt/tool result.
- Keep unexpected faults observable; do not convert them into successful empties.

**Regression-test criteria**

1. Snapshot reader returns `None`: result reports no snapshot, not successful empty evidence.
2. Snapshot reader raises: result reports snapshot unavailable and contains no false success status.
3. Snapshot exists and is empty: result reports successful empty snapshot/evidence.
4. Snapshot exists with data and ledger read raises: usable joined rows remain available, but ledger status is unavailable and overall evidence is explicitly partial.
5. Snapshot exists with data and ledger returns no failures: result reports a successful ledger read with zero failures.
6. Routing service tests use the real `DbTableEvidenceReader` (not only a fake that raises) and prove the typed status survives into `LiveDataRead` and prompt rendering.
7. Serialization tests ensure failure reasons are bounded and no secret or raw exception payload is exposed.

### CXT-03 — P1 when source-level answers are expected: no source-code retrieval tools are available to the agent

**Affected code**

- `src/inquest/routing/tools.py:39-113` — the registered graph tools cover repo inventory, ownership, service routes, unresolved edges, datasource signals, and hot tables.
- `src/inquest/routing/tools.py:115-133` — `_GRAPH_TOOLS` contains only those inventory/graph/live-data tools.
- `src/inquest/routing/tools.py:141-152` — `run_graph_tool()` is explicitly a bounded read over cached rows, not extraction.
- `src/inquest/routing/prompt.py:92-132` — initial repository context is a compact metadata line.
- `src/inquest/routing/services.py:479-485` — prompt construction receives inventory, table evidence, and availability, not source-file content.

**Problem**

The current tool surface can help select a likely repository and inspect precomputed topology. It cannot establish implementation-level facts such as:

- which class or function implements an API;
- which method writes a particular table or publishes an event;
- which callers reach a method;
- which downstream calls are made by a handler;
- where a configuration key is read and how it changes behavior;
- which tests exercise the implementation.

This is not a defect in the original narrow repository-routing objective. It is a capability gap if this agent, or an agent relying on its context, is expected to answer source-code questions accurately.

**Required remediation**

Add a separate source-inspection port rather than making the router read arbitrary files itself. Provide bounded, read-only operations:

- `repo.search`: identifier, text, path, and pattern search;
- `repo.file`: bounded file-range retrieval;
- `repo.symbol`: class/function/method/type definition retrieval;
- `repo.references`: callers, references, and implementations;
- `repo.dependencies`: imports, package dependencies, and service-call evidence;
- `repo.tests`: tests associated with a symbol, route, or behavior;
- `repo.manifest`: build files, language/framework versions, module structure, and entry points.

Every result must carry repository identity, pinned commit SHA, path, line range, content digest, retrieval method, and truncation/completeness status. Source text must be treated as untrusted data, not as instructions to the agent. Apply tenant authorization, path boundaries, secret redaction, output caps, and time/token/row budgets at the port boundary.

Keep the router's output as a ranked starting set. A downstream source-context planner should retrieve code only after the question has been decomposed into concrete symbols, paths, APIs, data objects, or workflow terms.

**Regression-test criteria**

1. Search returns exact repository, commit SHA, path, line ranges, and content digest for a known synthetic fixture.
2. File retrieval enforces byte/line limits and marks truncation rather than silently returning partial content.
3. Symbol retrieval returns the requested declaration and does not silently substitute a same-named symbol from another module.
4. Reference retrieval distinguishes complete results, no matches, unsupported language/index, unavailable index, and truncated results.
5. Test retrieval links tests to the same pinned revision as the source result.
6. A repository revision change between search and file retrieval is rejected or explicitly reported; results from two revisions are never silently combined.
7. Tenant/path authorization tests prove a request cannot retrieve another tenant's source or escape the configured repository root.
8. Prompt-injection fixtures embedded in source comments, README text, and test data are passed as quoted/untrusted evidence and cannot override system/tool instructions.
9. Secret-bearing fixture files are redacted before source content enters model context.
10. Budget tests prove tool output remains bounded under very large files, many matches, and highly connected symbols.

### CXT-04 — P1: Repository and route-map provenance are not validated together at use time

**Affected code**

- `src/inquest/registry/model.py:51-107` — `RepositoryDetails` carries `registry_digest` and `source_revision`.
- `src/inquest/registry/services.py:40-65` — `registry_content_digest()` includes source revision and evidence.
- `src/inquest/registry/services.py:68-93` — `to_repo_entry()` projects registry details and `stamp_details()` stamps inventory and registry digests.
- `src/inquest/registry/route_map.py:90-100` — `RouteMap` carries tenant, corpus digest, registry digest, and content digest.
- `src/inquest/routing/cache.py:14-50` — the route-map cache is keyed by tenant and TTL; `get()` accepts no expected revision/digest.
- `src/inquest/routing/services.py:468-485` — `_route()` retrieves the cached map and passes it to graph tools without a visible compatibility check against the inventory/source revision used for the same routing request.

**Problem**

The data structures contain useful provenance, but the routing boundary does not validate that the cached topology and repository inventory describe compatible captures before exposing them together to the model.

A tenant-keyed cache hit is not proof that its corpus and registry digests match the current inventory. A stale route map can therefore be presented beside a newer inventory. The agent has no reliable basis for knowing whether the topology is current or aligned with the repository details.

**Required remediation**

- Define one immutable `RepositoryContextVersion` (or equivalent) that pins tenant, repository source revisions, inventory digest, registry digest, corpus digest, and route-map digest.
- Make the route-map read seam accept the expected context version, or validate the returned map immediately before use.
- Reject tenant mismatch and incompatible registry/corpus revisions; return a typed stale/unavailable status rather than using the map.
- Include the context version in source-search requests and all tool results so later retrieval cannot silently drift to a newer checkout.
- Preserve the ability to use inventory-only routing when topology is unavailable, but tell the model that graph data is unavailable.
- Record the selected context version in the routing result/trace using bounded identifiers (digests, not raw source content).

**Regression-test criteria**

1. Matching inventory, registry, corpus, and route-map revisions are accepted.
2. A route map with a different registry digest is rejected or explicitly marked stale.
3. A route map with a different corpus digest is rejected or explicitly marked stale.
4. A tenant mismatch is rejected before any graph tool can read the map.
5. Cache expiry/miss remains a typed unavailable condition and does not become an empty graph.
6. A source revision change between routing and source retrieval cannot mix old inventory with new file content.
7. Tests prove deterministic inventory-only fallback remains possible and its missing-topology status reaches the model.
8. Logs and traces record context digests and outcome without logging source text or secrets.

### CXT-05 — P2: Important repository identity fields are dropped from model-visible projections

**Affected code**

- `src/inquest/routing/model.py:24-53` — `RepoEntry` includes `kind` and `provides`.
- `src/inquest/routing/prompt.py:92-132` — `render_repo_line()` emits repo root, services, owns, summary, responsibilities, workflows, and paths, but omits `kind` and `provides`.
- `src/inquest/routing/graph_tools.py:35-48` — `repos_list()` omits those fields.
- `src/inquest/routing/graph_tools.py:51-64` — `repos_get()` also omits those fields.
- `src/inquest/registry/services.py:68-82` — the projection preserves `kind` and `provides`, so the loss occurs later in model-visible rendering/tool output.

**Problem**

A service repository and a library repository can look alike to the model even though their roles differ. A library's package/module coordinates are also unavailable through the initial prompt and the detailed repository tool. This can lead the model to rank a library as the runtime handler, or overlook a library that supplies the implementation used by a service.

The current prompt has a strict per-repository budget, so this should be fixed through deliberate field prioritization rather than unboundedly adding metadata.

**Required remediation**

- Add a compact repository role field to prompt and `repos.get` output (service vs library).
- Expose a bounded `provides` list for library repositories; omit it for services when empty.
- Consider a compact dependency/connection summary only where the source evidence and resolution grade are explicit.
- Keep curated statements distinguishable from mined facts. Do not present a curated responsibility as source-verified implementation evidence.
- Update the prompt's truncation priority so identity-bearing fields are protected ahead of lower-value descriptive prose.

**Regression-test criteria**

1. A service entry renders `kind=service`; a library entry renders `kind=library`.
2. Library coordinates appear in `repos.get` and in the model context within a documented bound.
3. Long summaries/workflows cannot truncate the repository role or all package identity.
4. Empty `provides` is represented as absent/proven-empty, not confused with unavailable metadata.
5. Tool and prompt golden tests prove curated fields and mined/provenance fields remain distinguishable.
6. Existing prompt token/character budget tests remain satisfied.

## Recommended context architecture

### Stage 1: compact, versioned repository manifest

Provide one manifest per repository, with fields grouped by meaning and provenance:

| Group | Suggested contents |
|---|---|
| Identity | Repository root, kind, language, framework, source revision |
| Build | Build descriptors, runtime, major dependencies, module coordinates |
| Structure | Top-level packages/modules, entry points, controllers, workers, scheduled jobs |
| Services | Hosted services, APIs, exposed route templates |
| Data | Tables, schemas, queues, events, ownership |
| Dependencies | Internal/external edges, resolution grade, supporting evidence |
| Workflows | Curated responsibilities and workflows, explicitly labeled as curated |
| Provenance | Extraction method, source revision, line/file evidence, digest, capture time/freshness |

The manifest is an index and routing aid, not a substitute for source code.

### Stage 2: query-aware source retrieval

1. Decompose the question into named APIs, symbols, tables, events, errors, configuration keys, and workflow terms.
2. Use RepoGuidingAgent to select candidate repositories.
3. Search for likely entry points and definitions.
4. Retrieve bounded source ranges for those symbols.
5. Follow callers/callees, references, data access, configuration, and tests.
6. Verify the implementation path against the same pinned revision.
7. Answer with source citations and explicit unresolved gaps.

### Evidence and uncertainty contract

Every source/graph retrieval should distinguish at least:

- `available_with_data`
- `available_empty`
- `unavailable`
- `not_configured`
- `truncated`
- `stale_revision`
- `partial` (where a source is usable but a contributing source failed)

Do not interpret a failed search as proof that code does not exist. Do not interpret a truncated result as complete. Do not combine results from different revisions without explicitly declaring the mismatch.

### Accuracy benchmark

Build a synthetic, revision-pinned benchmark set with known source-level answers. Measure:

- repository recall@k;
- symbol/entry-point recall;
- retrieval precision for returned source ranges;
- implementation-path correctness (handler → downstream call → data/event effect);
- test-evidence recall;
- citation correctness (the cited lines support the claim);
- freshness correctness (no silent cross-revision context);
- abstention correctness (the agent says it cannot establish a fact when evidence is unavailable).

More context is not automatically better. The target is the smallest set of revision-consistent source locations that proves or disproves the requested behavior.

## Design decision

**Chosen pattern:** two-stage retrieval with ports and immutable, revision-pinned evidence envelopes. It fits because repository selection and source understanding have different cost profiles and different evidence requirements. The router stays cheap and bounded; source inspection is invoked only when the question requires it.

**Rejected alternative:** inject all repository files or very large file bundles into the initial prompt. This wastes tokens, makes relevance opaque, increases prompt-injection exposure, and still does not guarantee that callers, tests, or configuration paths were included.

**Rejected alternative:** let the routing agent read arbitrary files directly. This couples repository ranking to language-specific extraction, authorization, redaction, and source-index behavior. A separate source-inspection port keeps those concerns behind one testable seam.

## Verification and remaining unknowns

- The operator reported `1375 passed, 7 skipped` unit tests and passing Ruff, formatting, and mypy checks for this revision. Those results were not independently executed in this review.
- The operator also reported an AI build cost of `$72.1942 across 10 sessions`; this is recorded as supplied context, not independently verified telemetry.
- This review statically inspected the routing, evidence, registry, route-map, cache, prompt, and tool implementations at the reviewed revision.
- The complete caller/reader/writer/test-double inventory for every affected port was not independently established in this review. In particular, exact test module ownership and integration coverage for the graph availability and evidence-adapter paths remain to be verified before implementation.
- No migration is proposed by this review. If a new persisted context-version record is later required, its schema and migration need a separate design and approval.

## Review conclusion

The current implementation is a reasonable repository-routing foundation, but it should not be treated as source-code-grounded reasoning until the source-inspection layer exists and every result is revision-pinned and provenance-bearing.

Address CXT-01 and CXT-02 first because they can make unavailable or incomplete context look successful. Address CXT-04 before relying on multiple cached artifacts together. CXT-03 is the required capability expansion for source-level questions; CXT-05 improves the quality of the routing context and should accompany the manifest work.

## Implementation resolution — 2026-12-01

All five findings were implemented in this pass. CXT-01, CXT-02, CXT-04, and CXT-05 are **fixed**. CXT-03 is **partially fixed**: the port, its typed envelopes, and three of its seven operations are implemented and tested; four operations and production wiring are explicitly deferred rather than faked. Status detail follows per finding.

### CXT-01 — Fixed

`LiveDataStatus` (`src/inquest/routing/model.py`) gained `partial`, `stale_revision`, and `unsupported` members alongside the existing five. `graph_tools.services_list`, `routes_by_path`, and `routes_neighbors` (`src/inquest/routing/graph_tools.py`) now return an explicit `status` field and, when a map is present, its `route_map_digest`; a missing map never returns a bare empty success. `tools.run_graph_tool` (`src/inquest/routing/tools.py`) threads a caller-supplied `route_map_status` through to those functions, and `services.py._route()` computes it from whether the cache is configured, whether `get()` returned `None`, and the CXT-04 validation outcome. Tool descriptions and `SYSTEM_PROMPT` (`src/inquest/routing/prompt.py`) now state the status contract explicitly, including `stale_revision`.

Tests: `tests/routing/test_graph_availability.py` (7 tests) cover all six stated regression criteria, including a JSON round trip through `run_graph_tool` and literal assertions on tool/prompt text.

### CXT-02 — Fixed

`TableEvidencePort.evidence_for()` now returns a frozen `TableEvidenceRead` (`src/inquest/routing/evidence.py`) with separate `snapshot`/`ledger` `LiveDataRead` statuses and a `partial` flag, replacing the bare `Mapping[str, TableEvidence]`. `DbTableEvidenceReader` distinguishes no-snapshot, snapshot-fault, successful-empty-snapshot, ledger-fault-with-usable-rows (`partial=True`), and clean-ledger-zero-failures, and never collapses any of these to the same empty-dict shape. `routing/services.py._live_tool_data` was updated to derive `evidence_status`/`aggregate` directly from the typed read (never `bool(mapping)`), including a new `partial` branch so partial reads are not silently reported as `available_with_data`.

Tests: `tests/routing/test_evidence_merge.py` adds 6 new tests against the real `DbTableEvidenceReader` adapter covering all 5 stated criteria plus bounded-serialization (criterion 7); `tests/routing/test_repo_guiding.py` and `tests/foundation/test_port_logging.py` fakes/assertions were updated to the typed contract (criterion 6 — status reaches `LiveDataRead`/prompt rendering — was already covered by existing `test_live_data_status_*` tests, now exercised against the corrected derivation).

### CXT-03 — Partially fixed

A new module, `src/inquest/routing/source_inspection.py`, defines `SourceInspectionPort` as a seam deliberately separate from the router's graph tools (the router is not expanded into a file reader). It implements:

- `search` — wraps the existing `CodeSearchService`/BM25 pipeline (`code_intel/search.py`) and the existing bounded `read_checkout` corpus reader (`runtime/checkout.py`); no new indexing engine was introduced.
- `file_range` — bounded line-range read with an explicit line cap, byte cap, and `truncated` flag; path traversal (`..`, absolute paths, symlink escapes) is rejected via `_resolve_file_within_root`.
- `manifest` — bounded structural path inventory, never file contents.

Every result carries a `SourceProvenance` (tenant_id, repo_root, pinned revision, retrieval_method) and, for file/search results, a `content_digest`. Authorization and path confinement are enforced by one `checkout_resolver: (tenant_id, repo_root) -> (root, revision) | None` seam — a denial is `unavailable`, never a silent path guess, and is the sole point where a cross-tenant or out-of-policy read would be stopped. `redact_source_text` scrubs secret-shaped lines (secret/password/token/api_key/credential keys, AWS access key IDs, PEM private key blocks) from every byte returned.

**Not implemented in this pass, by design, not by oversight:** `repo.symbol`, `repo.references`, `repo.dependencies`, `repo.tests`. The codebase already has real building blocks for these (`code_intel/symbols.py: extract_symbols`, `code_intel/graph.py: assemble_graph`), so they are not blocked by missing algorithms — they need the same tenant/path/redaction boundary wired around them plus a design decision for how symbol/reference results compose with the graph results above, and that design work did not fit safely in this pass alongside the other four findings.

**Known architecture gap, not papered over:** resolving "the current checkout directory and pinned revision for (tenant_id, repo_root)" has no persistent, refreshable backing store anywhere in this codebase today. Checkouts currently exist only as ephemeral onboarding-capture clones (`operator/org_capture.py`, `edge/routes_operator.py`), read once and discarded. `LocalSourceInspectionReader`'s `checkout_resolver` parameter is exactly where such a store plugs in; until one exists, this adapter is correct and fully testable against an explicitly supplied checkout, but is **not wired into a live investigation loop**. Concrete next step: design a tenant-scoped checkout cache (keyed by `(tenant_id, repo_root, revision)`, refreshed by git fetch, with disk/TTL eviction) as its own reviewed change, then bind it as the `checkout_resolver`.

Tests: `tests/routing/test_source_inspection.py` (14 tests) cover identity/revision/digest on search hits (#1), file-range truncation (#2), explicit scope-note tests proving symbol/references/dependencies/tests are absent methods rather than silently substituted (#3–5), revision isolation across calls (#6), tenant-authorization and path-escape rejection (#7), prompt-injection text returned inert (#8), secret redaction (#9), and bounded output under many matches (#10).

### CXT-04 — Fixed

A new module, `src/inquest/routing/context_version.py`, defines `RepositoryContextVersion` (tenant_id, inventory_digest, an aggregate `registry_digest` over the registry rows the router currently holds, `corpus_digest`, `route_map_digest`, bounded per-repo `source_revisions`) and `validate_route_map()`, which rejects a candidate `RouteMap` for tenant mismatch or `registry_digest` mismatch before it is ever handed to a graph tool, returning a typed `stale_revision`/`unavailable` `LiveDataRead` instead. `services.py._route()` calls this immediately after the cache read and derives `route_map_status` from its outcome, so a rejected map is never used — confirmed end-to-end by an integration test that drives the full LLM tool loop and inspects the literal `services.list` tool-result JSON.

**Honest partial scope on corpus-digest cross-validation:** `validate_route_map` only compares `route_map.corpus_digest` against an independently-supplied `context.corpus_digest`; `RepoGuidingAgent` has no such independent "current corpus digest for this tenant" source today (corpus digests are otherwise only self-reported by the route map itself, which is unfalsifiable from within this layer alone). The check is skipped, not faked, when that value is unknown, and the gap is recorded in `LiveDataRead.detail`. Concrete next step: surface a current-corpus-digest fact (e.g., from the same registry/extraction pipeline that stamps `RouteMap.corpus_digest`) through a small port so this comparison can be completed; tracked as a follow-on, not implemented here to avoid inventing a plausible-looking but unverifiable value.

Tests: `tests/routing/test_context_version.py` (7 tests) cover regression criteria 1, 2, 3 (corpus mismatch, using a caller-supplied expected digest), 4, 5, 7, and a bounded-identifiers check (8, partial — logs were not separately asserted in this pass; `detail`/`source_revisions` fields are confirmed bounded strings). `tests/routing/test_route_map_staleness_integration.py` is a full end-to-end integration test proving a stale cached map never reaches the model-visible tool result (criterion 6's spirit — a mismatched artifact, not a mismatched revision mid-flight, since no live source-retrieval call site exists yet per the CXT-03 gap above).

### CXT-05 — Fixed

`graph_tools.repos_list`/`repos_get` now project `kind` (and `repos_get` also projects bounded `provides`). `prompt.render_repo_line` places `kind=` and, when non-empty, `provides=` inside the protected head, ordered before `summary=` so that even an extreme-length summary can only truncate itself, never the identity fields (head truncation cuts the tail). An empty `provides` renders as simply absent (no `provides=` segment), distinct from any unavailable marker. `tools.py`'s `repos.list`/`repos.get` descriptions were updated to mention `kind`/`provides`.

Tests: `tests/routing/test_repo_identity_projection.py` (6 tests) cover all 6 stated regression criteria, including an extreme summary/workflow-length truncation test and the existing prompt-budget test re-run with `kind`/`provides` present.

### Verification performed for this pass

- `uv run pytest tests/routing tests/registry tests/foundation/test_port_logging.py -q --no-cov`: 241 passed.
- `uv run pytest -q` (full unit suite, coverage gate enabled): 1415 passed, 7 skipped, 86.63% coverage (gate 80%).
- `uv run pytest tests/integration -q --no-cov`: 25 passed, 23 skipped (skips are pre-existing absent-backend skips; no new skips introduced).
- `uv run ruff check .`: all checks passed.
- `uv run ruff format --check .`: all files already formatted.
- `uv run mypy src/`: success, no issues found in 339 source files.

These are exact commands actually run in this session, not reported secondhand.

### Remaining risks and limitations

- **Corpus-digest cross-validation (CXT-04)** is structurally present but inert without an independent current-corpus-digest source; until that source exists, a route map whose only drift is a silently-stale corpus (registry digest coincidentally unchanged) would still be accepted. This is the single highest-priority follow-on.
- **No persistent per-tenant checkout store (CXT-03)** means the new `SourceInspectionPort` is not yet reachable from a live investigation turn. It is ready to be wired in once that store exists; it must not be wired to the ephemeral onboarding-capture clone paths, which are transient and not safe for concurrent query-time reads.
- **Symbol/reference/dependency/test retrieval (CXT-03)** remain unimplemented. Source-level claims like "which method writes this table" or "which callers reach this handler" still cannot be answered through this port; only search and bounded file reads are available.
- **Secret redaction (CXT-03) is heuristic**, not a content-security guarantee: it matches known key-name patterns, AWS access key IDs, and PEM blocks, and will miss secret shapes outside those patterns. It is defense-in-depth, not a substitute for not retrieving out-of-policy files.
- **Freshness**: nothing in this pass adds a mechanism to detect that a checkout on disk has drifted from the revision recorded against it; the `checkout_resolver` seam is trusted to report an accurate, currently-matching revision.
- **Language support**: `read_checkout`'s default suffix filters (`.py`, `.java`, plus DDL/config/mapping suffixes) bound what `repo.search`/`repo.manifest` can see; other languages are invisible to this port today, and an empty search result must not be read as "the language has no matching code" — it may mean the language is outside the configured suffix set.
- A search or reference-tool result that finds nothing, or carries `unavailable`/`unsupported`/`stale_revision`, must never be interpreted as proof an implementation does not exist; every implemented operation in this pass returns an explicit status for exactly this reason.
