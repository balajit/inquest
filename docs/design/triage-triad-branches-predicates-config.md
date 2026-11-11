# Design: Triage triad — Java branch facts, predicate replay without flashback, persisted CONFIG snapshots

Slice scope: three gaps from the triage-gap review, in dependency order. Java/Spring first; Python reuses the same envelopes later. No flashback assumed: replay binds `:effectiveDate` against live rows and records row versions, with a dormant `as_of` seam for later. CONFIG snapshots persist on the investigations chain. A pure ordered classifier consumes all three. No Drools parsing, no price-math verifier, no CACHE/TRACE families in this slice.

## Context

Production triage of wrong-or-missing offers fails in boolean combinations and untaken branches, not in single lines. The learning corpus proves the shape: `docs/learning/conditions-branches-analysis.md` demands `{condition, true_branch, false_branch, fault_if_wrong}` per decision plus `2^n` combination tables for `&&` chains; `docs/learning/wrong-price-triage.md` pins the `hh`-vs-`HH24` bind bug and single-vs-double discount application; `docs/learning/triage-problem-categories.md` orders causes `DATA → CONFIG → RUNTIME → ENV → CODE` with one fact per predicate.

The as-built platform cannot answer any of those. Branch conditions have zero explicit handling: `src/inquest/code_intel/java/facts.py:501-502` falls through to generic recursion, and `if_statement` appears nowhere in `src/inquest/code_intel/java/` (verified by grep). Predicate replay is eq-only: `PlannedFilter.op` is `Literal["eq"]` (`src/inquest/runtime/diagnostics.py:56-63`) with four reasons (`src/inquest/runtime/diagnostics.py:47-53`), so window, max-effective, max-level, and channel-IN predicates are inexpressible. CONFIG has parsers but no evidence path: `src/inquest/code_intel/resources.py` parses properties/YAML and redacts secrets, but no `EvidenceSource.CONFIG` exists (`src/inquest/evidence/model.py:19-26` closes at five), and no onboarding path calls `merge_configs`/`order_configs` (verified UNKNOWN in both `org_capture.py` and `routes_operator.py`). The ordered classifier exists only as prose in `docs/learning/`; `src/` has no classifier, and only infra failure kinds (`timeout`, `auth_failed`, …) where the triage taxonomy belongs.

## References

- `docs/learning/conditions-branches-analysis.md` — branch-fact shape and worked `&&` tables this design encodes.
- `docs/learning/wrong-price-triage.md` — bind-bug and double-apply faults the replay extension must reproduce.
- `docs/learning/triage-problem-categories.md` — Loop2 cause order and Loop3 agent tasks the classifier implements.
- `docs/learning/llm-fact-platform-design.md` — fact envelope (`fact_id`, evidence, confidence) the branch facts follow.
- `docs/learning/investigation-platform-blueprint.md` — fault-classifier order and snapshot-bundle proposal.
- `src/inquest/runtime/diagnostics.py:431-500` — planner to extend; `src/inquest/evidence/fanout.py:431-491` — ROW collector to reuse; `src/inquest/reasoning/loop.py:192-287` — turn sequence the classifier plugs into after compile (`:244-257`) and before provider (`:258-264`).
- `src/inquest/runtime/db.py:576-658` — catalog snapshot port/store pattern CONFIG copies.
- `docs/requirements/REQ-db-003.md` (draft), `docs/design/datasource-analyzer.md` — neighboring diagnostic/query-bank work this slice must not break.

## Goals / Non-Goals

- Branch facts for Java/Spring: condition text, normalized AND-OR tree, true/false file ranges, mutated-state list, combination rows for `&&` chains.
- Predicate replay without flashback: range and window ops, three new plan reasons, verbatim bind logging, no-flashback honesty marking (`PARTIAL` with row versions when rows moved).
- Persisted CONFIG snapshots with fingerprinting, golden diff, and a new `CONFIG` evidence family.
- Ordered pure classifier over compiled context plus replay plus diff, emitting primary plus ranked alternates.
- Non-goals: Python branch facts (same envelopes later); `.drl`/Drools extraction; APPD/MPD/EDP price-math verification; CACHE and TRACE families; negative-evidence fact store; any flashback wiring beyond the dormant field.

## Decisions

### D1: New `CodeBranchPort`, not an extension of `CodeFactsPort`

A new module `src/inquest/code_intel/branches.py` owns `BranchFact`, `BranchRequest`, `BranchResult`, and `CodeBranchPort` (runtime-checkable Protocol), with `CodeBranchService` and a `java/branches.py` resolver. The pattern is ports behind protocols with a single seam: one port, one service, one builder addition, mirroring `facts.py:91-184`. Rejected: extending `CodeFactsResult` with branch rows. That would change the TABLE collector contract (`fanout.py:218-238` destructures `facts.db_operations`), invalidate `test_c05_facts.py` goldens, and mix two certainty models. Rejected: storing ASTs in snapshots. Parsing is deterministic from a pinned revision (`RevisionScope` already carries `repo_ref`/`revision`), so recompute beats storage; snapshots would double catalog size for data that never changes under a pin.

### D2: Planner gains range/window ops and three reasons, same guardrails

`PlannedFilter.op` grows from `Literal["eq"]` to `Literal["eq","gte","lte","gt","lt","in","between"]`; `PlanReason` gains `WINDOW`, `MAX_EFFECTIVE`, `MAX_LEVEL`. `build_statement` (`diagnostics.py:294-317`) renders comparisons and `IN` lists from the same allowlisted `sa.Table` path; `build_template` keeps `?`-only placeholders so `template_hash` still covers shape without values. `_filters_for` (`diagnostics.py:410-428`) learns numeric-term range mapping and date-term window mapping; every replay logs verbatim binds (`query_terms` plus resolved bind values) so the `hh`-vs-`HH24` class is reproducible. The pattern is read-then-decide-then-write with no ambient state: read live catalog, decide admissibility via grants plus bank `revalidate`, then write the bank entry and execute. Rejected: free-text SQL from terms. It bypasses `validate_select_only`, is unbankable by shape, and reintroduces injection at the exact boundary the query bank was built to close. Rejected: flashback now. The DBA is absent; D3 keeps the seam dormant instead.

### D3: `as_of` rides as a dormant, validated field

`DiagnosticQuestion` gains `as_of: datetime | None = None`, validated (UTC, not future) and ignored by `build_final` until the DBA confirms flashback. Rows always carry `evaluated_at` plus the row's version markers (`EFCTV_DT`, `ORA_ROWSCIND` where the dialect exposes it). When `evaluated_at` postdates the incident timestamp and the row version differs, the verdict is `PARTIAL` with `next_probe: flashback-replay`, never a confident DATA/CODE claim. This is version-pinned behavior, not env-switched: in-flight rows keep their version, new rows take current, and no environment variable changes predicate semantics. Rejected: blocking the slice on flashback. The predicate shapes are identical either way; only the statement wrapper changes later.

### D4: CONFIG snapshots persist in runtime, mirroring the catalog snapshot

New `ConfigSnapshotPort` (`get`/`put`/`touch`/`diff`, sync plus async twins) over a `config_snapshot` investigations-chain table, owned by `src/inquest/runtime/` beside `DatabaseCatalogService` (`db.py:1404-1793`). Same contract: fingerprint content hash, `touch` on unchanged, rebuild on mismatch, tenant RLS, TTL plus janitor. Capture merges via the existing `order_configs`/`merge_configs` (`resources.py:387-417`) with `redact_value` enforced before persistence — raw secrets never reach the table, following the `resources.py:345-349` precedent. Golden is per `(tenant, scope)` pin; diff output is a row list of flipped keys with old/new digests, never raw values for secret-shaped keys. Rejected: ephemeral corpus configs. Without persistence there is no golden, and every incident re-derives the baseline. Rejected: a new Kind-B component. Like catalog data, config snapshots are runtime-owned observations with no domain verdicts; a component would add manifest/interface/persistence ceremony for a follower of an established pattern.

### D5: `CONFIG` becomes the sixth evidence family, consulted after CATALOG

`EvidenceSource` gains `CONFIG = "config"`; `DEFAULT_ORDER` (`selector.py:11-17`) becomes `CODE, TABLE, CATALOG, CONFIG, LOG, ROW` (static snapshots before live systems, diagnostic rows last — unchanged rationale); the `_consult_order` mirror (`gateway.py:39-51`) moves in the same commit; `collectors` (`fanout.py:508-514`) gains `_collect_config`. The compiler needs no change: `_TABLE_FAMILIES` (`compiler.py:22`) stays as-is and CONFIG rows merge on the exact-ref branch of `_merge_key` (`compiler.py:28-32`), which is correct because config refs are `path:key` and never table-shaped. Rejected: a sidecar search index for configs. Config evidence is key-addressed (`path:key`), not free-text; BM25 over values would rank secrets-adjacent text and has no grant granularity below the file.

### D6: Classifier is a pure function over compiled context, not a loop branch

New `src/inquest/reasoning/classifier.py` exposes `classify(compiled, replay, config_diff) -> ClassificationResult` with no ports, no I/O, no model calls. Strategies run in fixed order (session-wiring, cache-heuristic, CONFIG diff hit, Oracle predicate fail, rule/content heuristic, runtime auth/timeout/breaker, env scope-miss); each returns match-plus-`fact_ids` or pass; output is primary plus ranked alternates, never a silent tie. The loop calls it between compile (`loop.py:244-257`) and prompt (`loop.py:258-264`) and appends the result to the planner section (non-citable orientation, same as profile). The pattern names the choice: strategy-as-data beats an `if`-chain because order is testable as data and each strategy carries its own tests. Rejected: LLM verdicts. The classifier must be deterministic and citable; the model cites `fact_id`s afterward. Rejected: embedding the order in `_dispatch` (`loop.py:395-400`). That table dispatches agent actions, not triage causes; mixing them breaks the closed-action contract and its 736-line test.

### D7: Idempotency and observability follow the existing checklist, no new machinery

Branch extraction is stateless recompute (no keys). Query-bank entries keep `?`-template ids (unchanged). Config snapshots dedupe naturally on `(tenant_id, scope, fingerprint)` — resubmission touches instead of duplicating, mirroring `CatalogSnapshotRepository`. Every new boundary gets `@traced` plus `@timed` sharing one operation string, one DEBUG entry with full input detail only where INFO does not repeat it, one INFO landmark or WARNING on refusal, and `tests/foundation/test_port_logging.py` assertions for one DEBUG plus one terminal line with identifiers and no payload text. Typed failures reuse `FailureKind`; absence stays `miss_reason`, never a provider failure.

## Data Storage

Investigations chain, RLS `<table>_tenant_isolation` on `app.tenant_id`, `id UUID PK default uuid4`, `created_at`/`updated_at` server defaults. Migration `0019` (after the in-flight `0018_table_failure_ledger.py`, which is currently untracked — this slice rebases onto the landed `0018` and does not renumber it).

```python
config_snapshot: tenant_id String(128) indexed; scope String(256) (datasource or repo scope the capture covers);
    fingerprint String(64) (sha256 of canonical merged key/value pairs); payload JSONB (redacted merged entries);
    entry_count Integer; captured_at DateTime(timezone=True); expires_at DateTime(timezone=True) nullable.
    Constraints: uq_config_tenant_scope_fp (tenant_id, scope, fingerprint); ix_config_tenant_scope_taken (tenant_id, scope, captured_at).
```

No backfill: the table starts empty; first capture per scope becomes the golden only after explicit approval (unapproved captures are `provisional`, diffable but never golden). TTL 90 days with janitor sweep, mirroring `stats_retention_days=90` (`operator/config.py:47-48`).

## Data Structures

All shared shapes are frozen Pydantic models with closed vocabularies. No ad-hoc dicts cross any port.

```python
class BranchFact(BaseModel, frozen=True):
    fact_id: str  # stable: sha256(path + normalized condition)[:16]
    file: str  # repo-relative path
    line: int  # if-line
    condition: str  # exact source text, e.g. "!forcePeoLiveCall && !selectionsMatch"
    norm_tree: str  # normalized AND-OR, e.g. "(NOT A) AND (NOT B)"
    true_range: tuple[int, int]  # file lines of the taken branch
    false_range: tuple[int, int]  # file lines of the else/fallthrough
    combo_rows: tuple[ComboRow, ...]  # 2^n rows for && chains, capped
    mutated_state: tuple[str, ...]  # e.g. ("skips Redis lookup", "falls through to live PEO:1146")
    certainty: Literal["observed", "partial"]  # partial when chain capped or scope unresolved
```

```python
class PlannedFilter(BaseModel, frozen=True):  # extended, diagnostics.py:56-63
    column: str
    op: Literal["eq", "gte", "lte", "gt", "lt", "in", "between"]
    value: str | int | float | bool | None | tuple[...]  # tuple only with "between"/"in"


class PlanReason(StrEnum):  # extended, diagnostics.py:47-53
    PK_LOOKUP, FK_JOIN, RECENCY, EXISTENCE  # unchanged
    WINDOW  # EFCTV window contains :effectiveDate
    MAX_EFFECTIVE  # EFCTV_DT = max(<= :effectiveDate)
    MAX_LEVEL  # market/scope winner row


class DiagnosticQuestion(BaseModel, frozen=True):  # extended
    ...  # existing fields unchanged (diagnostics.py:111-123)
    as_of: datetime | None = None  # dormant until flashback; validated UTC, not future


class ClassificationResult(BaseModel, frozen=True):
    primary: FaultCause  # Literal["session","cache","config","data","rule","runtime","env"]
    primary_facts: tuple[str, ...]  # fact_ids cited
    alternates: tuple[AlternateCause, ...]  # (cause, fact_ids) ranked, possibly empty
    unknowns: tuple[str, ...]  # explicit next_probes, never silent
```

Access patterns, stated plainly. Branch facts are keyed by `fact_id` and ordered by `(file, line)`; ties break by condition hash, so identical conditions in overloads stay distinct rows. Combination rows are ordered by binary counting over the normalized conjunct order and merged with a conflict rule of first-match-wins per the classifier order. Planner candidates are keyed by `(datasource, casefolded table)` (existing `_qualified_table_index`, `diagnostics.py:222-230`) and ordered PK-then-FK-then-recency (existing `plan_queries` shape); `in`/`between` values are bounded by the existing `row_limit=100` and `max_queries_per_pull=4` ceilings plus a new cap of 16 combination rows per `&&` chain — longer chains emit `certainty=partial` with `truncated` set, never silently dropped. Config snapshots are keyed by `(tenant_id, scope, fingerprint)`, ordered newest-first, merged last-write-wins per `merge_configs`, bounded by 64 KB payload and 2000 entries (precedent: `_MAX_CONFIG_BYTES = 65536`, `capabilities.py:29`). Time cost per unit: branch extraction is O(parse nodes) per file under the existing `max_file_bytes = 524288` parse cap (`code_intel/config.py:14`) and checkout sweep caps; per run bounded by `MAX_CHECKOUT_FILES`-class ceilings at each call site. Space cost per table: one row per `(tenant, scope, fingerprint)` with 90-day TTL; query-bank growth unchanged (templates are value-free, `template_hash` covers shape only).

## Interfaces

| Port / surface | Shape | Owner |
|---|---|---|
| `CodeBranchPort.resolve(BranchRequest) -> BranchResult` | new Protocol, `runtime_checkable`; sync (parse is CPU, runs under `run_blocking` like facts) | `src/inquest/code_intel/branches.py` |
| `DiagnosticRunner.ask(...)` | signature unchanged except accepted `as_of` inside `DiagnosticQuestion`; same `DiagnosticEvidence` out | `src/inquest/runtime/diagnostics.py:633` |
| `ConfigSnapshotPort` (`capture`, `get`, `diff`, sync plus async twins) | new Protocol; `DbConfigSnapshotStore` implements | `src/inquest/runtime/config_store.py` (new) |
| `classify(compiled, replay, config_diff)` | pure function, no port | `src/inquest/reasoning/classifier.py` (new) |
| `EvidenceRequest.sources` | gains `CONFIG` as an accepted value; default consult order gains CONFIG fourth | `model.py`, `selector.py`, `gateway.py` |
| `POST /v1/evidence/retrieve` | no body change; `sources` may contain `"config"`; misses may contain `config` reasons | `routes_gateway.py:199-218` |
| `POST /v1/catalog/capture` | untouched | `routes_gateway.py:127-196` |
| Builders | `build_code_intelligence_services` returns a sixth member; `build_runtime_services` gains `build_config_snapshot_store`; `build_fanned_out_gateway` log line gains `config` | `code_intel/services.py:15`, `runtime/services.py`, `fanout.py:559` |

Error responses: branch parse failure is a per-file miss (`reason="empty"`, fail-open, never blocks CODE); CONFIG store write failure raises (fail-closed — a silent missing golden would corrupt every later diff); classifier never raises (worst case: primary `unknown` with probes). Grant mapping for CONFIG: `("config.read", scope, key)` per row, enforced in `_collect_config` like TABLE rows (`fanout.py:262-264` precedent); first refusal fails closed with `ungranted:<reason>`.

## Impact Analysis

Changes to existing code, with who calls, reads, writes, tests, and doubles each seam — or UNKNOWN where evidence ran out. Full evidence map: `docs/plans/triage-triad-impact-analysis.md`.

### Seam 1: `EvidenceSource` closed vocabulary (`model.py:19-26`)

Callers of the enum: `selector.py:11-17`, `gateway.py:39-51,92-101`, `fanout.py:508-515`, `compiler.py:22`, `config.py` ceilings. Readers: all C04 tests plus `test_evidence_routes.py`, `test_c02_loop.py`, `test_c02_compiler.py`. Writers: this slice (adds `CONFIG`). Tests pinning: `test_c04_gateway.py:80,176` (default/selector order assertions — must gain CONFIG in the same commit), `test_c04_fanout.py` row-shape tests. Doubles: `ScriptedEvidence` delegates to `InMemoryEvidenceGateway` (`tests/doubles/evidence_ports.py:17-31`) — no change needed, it filters by `request.sources` generically. Impact: any consumer matching exhaustively on the five members (the `collectors` dict at `fanout.py:508-514` raises `KeyError` on an unmapped member) must add its arm in the same commit — the compiler is safe (exact-ref fallback), the fanout is not. UNKNOWN: none — all five consumers found by grep.

### Seam 2: Fanout collectors and ceilings (`fanout.py:142-549`)

Callers: `FannedOutEvidenceGateway.retrieve` (`fanout.py:495`) via `asyncio.gather` (`:515`); `build_fanned_out_gateway` (`:552`). Readers: `routes_gateway.py:211`, `loop.py:233-240`, benchmark runner, five integration modules. Writers: this slice (new `_collect_config` mirroring `_collect_table`, `:205-302`). Tests: `test_c04_fanout.py` (family join/dedupe/grant-refusal/exhaustion pins, `:376-455`) plus `test_port_logging.py` evidence assertions. Doubles: real `CodeFactsService`/`CodeSearchService` in fanout tests — no code-port fakes exist (verified: `tests/doubles/` has no `code*`/`facts*`/`search*` modules), which also means the new branch service needs no fake; tests use the real service like `test_c05_facts.py:152-158` does. Impact: `provider_timeout_s = 5.0` (`config.py:16-18`) now covers six families; ROW keeps its own `timeout_budget_for` outer deadline (`fanout.py:454`). The interleave (`:525-531`) and `size != request.limit` truncation rule (`:534`) behave identically for the sixth family.

### Seam 3: Java facts pipeline (`java/facts.py`, `pipeline.py`, `services.py`)

Callers of `resolve_java`: exactly one production reader, `facts.py:118` (`CodeFactsService.resolve` at `:165`, consumed at `fanout.py:218` and `diagnostics.py:621`, plus `routes_operator.py:2999,3242` for scan/key-tables). Readers of `java/boundary.py`: `pipeline.py:16-20`, `route_signals.py:14`, `isolated.py:24`, `capabilities.py:203-210`, `registry/*`. Writers: this slice adds `java/branches.py`; `facts.py` itself is untouched. Tests: `test_c05_facts.py` (17 calls / 18 accesses goldens), `test_c05_pipeline.py`, `test_c05_java_boundary.py`, fixture trees under `tests/fixtures/c05/sample-java*/`. Doubles: none (real services). Capabilities golden: `test_c05_capabilities.py:15-92` pins `modules` tuple plus `kinds` tuple — registering `java.branches` SUPPORTS (new kinds `branch`, `condition`) requires updating this snapshot in the same commit, per the test's own docstring (`:16-19`). Impact: zero production behavior change until C04 calls the new port; parse budget inherits `max_file_bytes` and the tree-sitter Java grammar already loaded (`java/grammar.py:5-11`), with the pinned `tree-sitter-java>=0.23.5,<0.26.0` segfault guardrail (`pyproject.toml:24`) still applying.

### Seam 4: Diagnostics planner and runner (`diagnostics.py`, `mcp.py`, `querybank.py`)

Callers of `plan_queries`: `diagnostics.py:679` only; of `runner.ask`: `fanout.py:457`, one integration verbatim test, one port-logging test. Readers of `PlannedFilter`/`PlanReason`: `querybank.py` (`reason` persisted per `SavedQuery`), `build_template`/`build_final`, five C06 test modules. Writers: this slice (op vocabulary, reasons, `_filters_for`, `build_statement` arms, `as_of` field). Tests: `test_c06_diagnostics.py` (planner matrix `:86-183`, dedupe, budget scaling `:296-302`, gate matrix `:584-614`) — new ops need matrix rows; template-hash stability test (`:143`) must still pass since values stay out of the hash. Migration: none — `diagnostic_query_bank` (`0003`) stores templates and reasons as data; a new `reason` enum value is a data value, not a schema change (precedent: reasons were added without migration). Doubles: `ScriptedMcpQuery`, `ScriptedQueryBank`, `ScriptedCatalog` all survive unchanged; no `DiagnosticRunner` fake exists (tests construct the real runner) — unchanged. Impact: `validate_select_only` (`:191-210`) must accept the new rendered shapes (`BETWEEN`, `IN`, comparison ops) or every new plan fails closed at `:730`; `MAX_EFFECTIVE`/`MAX_LEVEL` subqueries must render through the same allowlisted `sa.Table` path or the guardrail story collapses. Live proof exists (`test_evidence_triage_shopboot_mcp.py:200-303`, Crystal sidecars) and must stay green.

### Seam 5: CONFIG parsers and corpus (`resources.py`, `checkout.py`, registry)

Callers of `parse_properties`/`parse_yaml`/`merge_configs`: `spring/combine.py:50`, `spring/datasources.py:174-176`, `capabilities.py:355-358`, `service_names.py:19` — none merge at onboarding (UNKNOWN verified: no `merge_configs` call in `org_capture.py` or `routes_operator.py`). Readers of `corpus.configs`: `routes_operator.py:3262` (entity binding) and one integration test only. Writers: this slice (new capture path `read_checkout → merge → redact → put`). Tests: `test_c05_resources.py`, `test_c05_spring_*`, `test_db_mapping_scan.py:53`. Doubles: none — configs are built inline (`CodeConfigDocument(...)`) with no `ScriptedConfigs` double; the new store gets an `assert_*_port_contract` double following `PresetSnapshots` (`tests/doubles/catalog_ports.py:153-181`). Impact: secret redaction moves from parse-time convention to a persistence precondition — any future caller of the store with unredacted payloads fails closed by contract test.

### Seam 6: Reasoning loop insertion point (`loop.py:232-264`)

Callers of `TurnLoopService.run_turn`: edge has no direct route (verified: `routes_operator.py` calls stores, never the loop); only benchmark runner and `test_reasoning_turn_live.py` drive it. Readers of `TurnResult`: `_finish` (`:289-322`), `_halt` (`:324-365`), `_dispatch` (`:367-422`). Writers: this slice appends classifier output to the planner section between compile and prompt — no signature changes to `run_turn`, `_dispatch`, or `TurnResult`, so `test_c02_loop.py` (736 lines: budgets, replay, halt, claim gating, dual-row routing) is unaffected unless the test asserts exact planner-section bytes (checked: it asserts structure, not bytes). Doubles: `ScriptedProvider`/`ScriptedCompiler`/`ScriptedMemory` survive; classifier is pure and needs no fake. Impact: one extra deterministic step per turn, zero extra provider calls, zero token cost (ledger accounts evidence rows at zero tokens already, `model.py:95-97`).

## Implementation Detail

Assembly order is strict: D1 (branch extractor plus port plus builder, golden fixtures under `tests/fixtures/c05/sample-java*/`) → D2 plus D3 (planner ops, reasons, bind logging, dormant `as_of`, shopboot live proof) → D4 plus D5 (migration `0019`, store, `_collect_config`, golden diff goldens) → D6 (classifier plus loop insertion plus planner-section rendering) → D7 (port-logging assertions for every new boundary).

```mermaid
graph TD
    E[POST /v1/evidence/retrieve routes_gateway.py:199] --> F[fanout.retrieve fanout.py:495]
    F --> C1[_collect_code :144 facts-free]
    F --> C2[_collect_table :207 facts.resolve :218 + tables.link :227]
    F --> C3[_collect_catalog :306 snapshot or reflect]
    F --> C4[_collect_config NEW merged snapshot + diff]
    F --> C5[_collect_log :372 ES match-only]
    F --> C6[_collect_row :433 planner :679 + bank + MCP]
    B[checkout read_checkout checkout.py:66] --> C2
    B --> C4
    F --> G[compiler _merge_key compiler.py:28]
    G --> L[loop _run_turn loop.py:192 classify after :257 before :258]
    L --> P[provider + dispatch :265-287]
    B2[branch.resolve NEW java/branches.py] --> C2
```

Trace end to end, as-built plus this slice (file:line for every hop; inferred links marked). `POST /v1/evidence/retrieve` hits `evidence_retrieve` (`routes_gateway.py:199-218`): `require_tenant` (`:204`), `require_services` (`:205`), `services.evidence.retrieve(body)` (`:211`) with an INFO landmark (`:212-217`). The service is the fanned-out gateway (`serve.py:170-172` wires real C05 services; `build_fanned_out_gateway` at `fanout.py:552`). `retrieve` (`fanout.py:495`) resolves order (`:507`), gathers the six collectors (`:515`), interleaves in selector order (`:525-531`), and pages under `max_limit = 200` (`config.py:15`, `:532-534`). TABLE flows through `CodeFactsService.resolve` (`facts.py:165` → `resolve_java`, `java/facts.py:123`) over `corpus.facts_docs` (`checkout.py:78,119`), then `CodeTableLinkService.link`; ROW flows through `_touchpoints_for_sources` (`diagnostics.py:600-629`, which itself calls `code_facts.resolve` at `:621`), `catalog.capture` (reflected or snapshot), `plan_queries` (`:679`), per-table grant gates (`_gate_tables`, `:755-801`, first refusal fails closed), `build_template` plus `template_hash`, bank `save`/`revalidate`, `build_final` for `oracle`/`postgresql` (`:337`), `validate_select_only`, `execute_with_retry` (`mcp.py:317-379`, five attempts, honored `Retry-After` capped at 30s), and `_render_rows` under the 262144-byte cap. CONFIG (new) flows through `read_checkout` configs (`checkout.py:114`) → merge plus redact → snapshot `put`/`touch` → `_collect_config` → grant check `("config.read", scope, key)` → rows. The loop (`loop.py:192-287`) replays by key (`:200-215`), enforces turn/token budgets (`:216-229`), routes (`:232`), retrieves (`:233-240`), compiles (`:244-257`), classifies (new, between `:257` and `:258`), prompts (`:258-264`), and dispatches one closed action (`:278-287`) with typed-halt on provider failure (`:265-277`). Back out: `EvidenceResult` rows plus misses → `CompiledContext` sections plus `absence:*` sections → classifier result in the planner section → `TurnResult` → (inferred, not read: BFF/operator polling reads recorded turns via operator routes — no direct loop-to-edge return path exists today).

Settings: `INQUEST_EVIDENCE_*` unchanged; diagnostics ceilings unchanged (`INQUEST_RUNTIME_*` via `DiagnosticQueryConfig`); new `INQUEST_CONFIG_SNAPSHOT_TTL_DAYS` (default 90) and `INQUEST_CONFIG_SNAPSHOT_MAX_BYTES` (default 65536) on the new store config. One `AsyncEngine` per process holds both chains; repositories take sessions, never engines.

## Migrations

Creation order: land the in-flight analyzer work first (untracked `0018_table_failure_ledger.py` plus metadata `0019_sweep_failed_tables.py` — currently uncommitted), then this slice's `0019_config_snapshot.py` on the investigations chain (number rebased to whatever follows the landed `0018`). No dual-schema readers at any point: the table is new, starts empty, golden promotion is explicit, and no code reads the old (nonexistent) shape. Offline upgrade/downgrade SQL tests plus env-gated live-PG isolation, following the `0002`/`0005` precedent. Metadata chain untouched.

## Testing Philosophy

Core prose: branch extraction gets deterministic unit tests over inline Java plus fixture goldens (every `if`/`else-if`/`else`, `&&` chains to the 16-combo cap, early returns, plus a `PARTIAL` case over the cap). Contract prose: every new port (`CodeBranchPort`, `ConfigSnapshotPort`) gets real-plus-fake contract tests; doubles live in `tests/doubles/` and are never importable from `src/`. Replay prose: planner matrix extended per op and reason; `template_hash` stability re-pinned; resubmitted captures touch instead of duplicating. Durable prose: repository round-trips on sqlite, RLS plus migration upgrade/downgrade offline, live-gated PG isolation. Edge prose: `CONFIG` in default-order assertions, grant-refusal mapping, failure-path proof for store-write failure. Integration is not unit tests: run `uv run pytest tests/integration -q` against the live dev estate (PG plus ES healthy at design time; shopboot stack for the replay proofs) at each phase completion, update `tests/integration/README.md` rows for the new family, and treat any new skip versus baseline as a finding. Never weaken an assertion to make red green — the capabilities golden (`test_c05_capabilities.py:15-92`) updates in the same commit as the registry change, with the diff reviewed, not rubber-stamped.

## Documentation Plan

This design doc is the implementer source; `docs/plans/recommendations.md` gains ledger entries for the triad (OPEN → PLANNED on acceptance). A `docs/requirements/REQ-triage-001.md` is owed before D6 lands (classifier acceptance: order, primary-plus-alternates invariant, unknown-with-probe invariant) — the design references learning prose today, and no design lands without its decisions traceable to requirements. The C05 component README and the integration suite README move with the change; architecture boundary notes move only if a component boundary does (it does not — runtime owns CONFIG like it owns catalog).

## Risks / Trade-offs

### Combinational blowup in `&&` chains

**Risk:** Real orchestrators chain six-plus conjuncts; full `2^n` tables explode the fact payload. **Mitigation:** Cap at 16 rows per chain; longer chains emit `certainty=partial` with the uncapped suffix named, never silently cut. The cap is a design constant with a test, not a tunable.

### Tree-sitter grammar fragility

**Risk:** `tree-sitter-java` is pinned below 0.26.0 for segfaults (`pyproject.toml:21-24`); new visitors touch more node types. **Mitigation:** The extractor visits only `if_statement`, `conditional_expression`, `switch_statement`, and boolean `binary_expression`/`unary_expression` nodes; everything else keeps the existing generic recursion. A grammar bump re-runs the fixture goldens before anything else.

### CONFIG cardinality and secret leakage

**Risk:** Per `(tenant, scope, fingerprint)` rows grow with capture frequency; a missed redaction persists a secret. **Mitigation:** 90-day TTL plus janitor (same as stats), 64 KB payload cap with refusal above it, redaction enforced at capture and re-asserted by contract test with secret-shaped fixtures. A redaction failure is a P0 finding, not a follow-up.

### No-flashback overconfidence

**Risk:** Live-row replay mislabels a moved row as a code bug. **Mitigation:** D3's `PARTIAL`-with-versions rule is mechanical (timestamps compared, not judged); the classifier cannot emit `data` or `code` primaries off replay alone without a version check. Flashback later narrows the unknowns without changing any verdict shape.

### Dirty-tree sequencing

**Risk:** The working tree carries uncommitted analyzer sweep work plus an untracked `0018` migration; this slice's `0019` collides by number and touches neighboring files (`fanout.py`, `diagnostics.py`, `db.py`). **Mitigation:** Land analyzer work first; rebase this slice; never renumber a landed migration. Verified at design time: `git status` shows 30 modified plus 4 untracked; units green on the touched seams (21 diagnostics, 29 fanout-plus-compiler) with dev PG/ES healthy.

## Accessibility

No user-facing surface ships in this slice: no routes added, no UI, no CLI. Machine surfaces stay actionable: `MissedSource.reason` keeps the closed vocabulary (`empty`, `ungranted:<reason>`, `unconfigured`, `truncated`), new CONFIG misses reuse it; HTTP mappings reuse existing typed errors (400 scope violations, 403 grant refusals); log lines carry tenant and scope identifiers with counts and digests, never payload text or raw query strings (port-logging tests enforce this).

## Residual unknowns

- Whether the DBA approves flashback (gates only the `as_of` wrapper, nothing else).
- Whether affiliate-channel-market config matrices arrive via checkout files, an API, or a DB table (capture adapter chosen at build; the store shape is source-agnostic).
- Whether `MAX_LEVEL` needs hierarchy-walk SQL or application-side parent-walk (decided at build from the first live catalog that exhibits level shadowing; default is SQL subquery, fallback is two-plan application join).
- Full unit gate status on the dirty tree (scoped suites green; whole-gate proof owed at first build commit).
