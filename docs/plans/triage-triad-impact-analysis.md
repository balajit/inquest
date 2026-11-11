# Triage triad — impact analysis

Scope: the three slices that unblock production triage (Java/Spring branch facts, predicate replay without flashback, persisted CONFIG snapshots plus ordered classifier). Every seam the work touches, with callers, readers, writers, tests, migrations, and doubles named from evidence. Anything not found is marked UNKNOWN rather than guessed.

## Seam 1 — Java branch extraction (new `CodeBranchPort`)

### Current state

```text
java/facts.py:501-502 falls through to generic recursion for every node without an explicit visit.
if_statement has zero explicit handling in src/inquest/code_intel/java/.
binary_expression is explicit only as a SQL-string fold (java/facts.py:437-444).
```

### Callers, readers, writers

```text
Writer: new src/inquest/code_intel/java/branches.py (does not exist yet).
Readers of the sibling resolver today: exactly one production reader of resolve_java,
facts.py:118 importing from java/facts.py:123. Boundary readers are wider
(pipeline.py:16-20, route_signals.py:14, registry assembly and route_map).
A new branches module is read by: the new CodeBranchPort service, the C04 TABLE
collector (opt-in second resolve call), and the C06 touchpoint builder.
No existing reader breaks: nothing imports a branches module today.
```

### Tests that pin current behavior

```text
components/c05-code-intelligence/tests/test_c05_facts.py — Java calls, field accesses, embedded SQL counts.
components/c05-code-intelligence/tests/test_c05_java_boundary.py — boundary extraction plus fallback.
components/c05-code-intelligence/tests/test_c05_pipeline.py — extract_corpus and isolated extraction.
components/c05-code-intelligence/tests/test_c05_capabilities.py:15-92 — golden registry snapshot
(modules tuple, languages, servers, clients, config formats, datasources, ddl dialects,
doc annotations, messaging, kinds). Adding a SUPPORTS entry forces a same-commit golden update.
tests/foundation/test_port_logging.py:652-769 — CodeFactsService boundary log assertions.
```

### Migration and doubles

```text
Migration: none. Branch facts are recomputed from the pinned revision on every pull;
nothing persists.
Doubles: none exist for any code port. Tests use real services via
build_code_intelligence_services (src/inquest/code_intel/services.py:15-30).
A ScriptedBranchPort double is optional; the default is real-service tests plus
golden fixtures, matching the facts precedent.
```

### What breaks and what does not

```text
Breaks: the capabilities golden (test_c05_capabilities.py:15-92) the moment a new
SUPPORTS descriptor registers. Update modules tuple, kinds tuple, and version
in the same commit or the gate goes red by design.
Does not break: facts.resolve contract (untouched), fanout TABLE collector
(new call is additive and fail-open), compiler merge keys (branch refs are
exact-ref rows, no merge-family change), edge routes (no route change).
```

### Cost and ceilings

```text
Time per file: linear in tree-sitter node count, bounded by the existing parse cap
max_file_bytes 524288 (src/inquest/code_intel/config.py:14, enforced parse.py:50-57).
Combination rows: capped at 64 per && chain (chains longer than 6 conjuncts record
PARTIAL plus truncated, never silently dropped).
Space per file: one frozen BranchFact per decision point plus one row per combination;
no cross-file state, no cache.
```

## Seam 2 — ROW planner extension (range and window ops)

### Current state

```text
PlannedFilter.op is Literal["eq"] only (src/inquest/runtime/diagnostics.py:56-63).
PlanReason is 4 members: PK_LOOKUP, FK_JOIN, RECENCY, EXISTENCE (diagnostics.py:47-53).
plan_queries branches: PK_LOOKUP (diagnostics.py:454-464), single-FK walk with
first-resolvable-parent break (diagnostics.py:465-486), RECENCY-or-EXISTENCE
fallback (diagnostics.py:487-498). _filters_for binds numeric terms only
(diagnostics.py:410-428).
```

### Callers, readers, writers

```text
Writer of plans: plan_queries (diagnostics.py:431-500), sole production caller at
diagnostics.py:679 inside DiagnosticRunner.ask (diagnostics.py:633-753).
Reader of the runner: fanout _collect_row (src/inquest/evidence/fanout.py:431-491,
ask at fanout.py:457, outer deadline at fanout.py:454 via timeout_budget_for
diagnostics.py:591-599). No other production ask() caller exists.
Statement renderers downstream of plans: build_statement (diagnostics.py:294-317),
build_template (diagnostics.py:320-327, qmark sqlite dialect), build_final
(diagnostics.py:329-342, oracle|postgresql via registry.load at diagnostics.py:337).
Guardrail: validate_select_only (diagnostics.py:191-210) sits between build_final
and every execution path (diagnostics.py:730-732 planned, diagnostics.py:845 verbatim).
Gate: _gate_tables (diagnostics.py:755-801), first refusal fails closed.
Bank: QueryBankPort save/get/list/record_execution with BANK_HARD_CAP 10000
(src/inquest/runtime/querybank.py:25-26, enforced repositories.py:397-403).
Template identity: template_hash over sql plus tables plus dialect, values never
hashed (diagnostics.py:345-348) — new ops change template text, old banked rows
revalidate by fingerprint and resolve check, never silently reused.
```

### Tests that pin current behavior

```text
components/c06-runtime/tests/test_c06_diagnostics.py — planner shapes (PK, FK join,
empty query, touchpoint scoping), template stability, fingerprint change,
validate_select_only matrix, tables_in_sql, dedupe, timeout budget scaling
(test asserts timeout_budget_for(1) equals timeout_budget_s at lines 296-302),
gate admit and refuse paths, revalidate changed-hash paths.
components/c06-runtime/tests/test_c06_mcp.py — registry exact match, row shapes,
error taxonomy, retry succeeds-then-stops and exhaustion, never-retry auth.
components/c06-runtime/tests/test_c06_querybank.py — 10000 cap fails loud, tenant
isolation, revalidate same-hash and changed-hash.
components/c04-evidence-gateway/tests/test_c04_fanout.py:376-455 — ROW joins planned
rows, empty question, grant refusal fails pull, exhaustion fails pull.
tests/integration/test_evidence_triage_shopboot_mcp.py — live Crystal round trip
both transports, typo verbatim failure text, full diagnostic pull agreement
sources code,table,catalog,log,row.
tests/integration/test_reasoning_turn_live.py — live ROW refs non-empty over six turns.
tests/foundation/test_port_logging.py:750-793 — DEBUG requested plus INFO completed
boundary pair for runner.ask, with no SELECT text in logs.
```

### Migration and doubles

```text
Migration: none for the planner extension. diagnostic_query_bank (migration 0003,
RLS tenant isolation, unique tenant plus query id) is reused unchanged; new op
spellings produce new template hashes, which coexist with old banked rows.
Doubles: ScriptedMcpQuery, FailingMcpQuery, DbErrorMcpQuery
(tests/doubles/mcp_ports.py:12-56); ScriptedQueryBank (tests/doubles/querybank_ports.py:11-55);
ScriptedCatalog (tests/doubles/catalog_ports.py:115-309). No DiagnosticRunner fake
exists anywhere: every test constructs the real runner over scripted ports.
The extension follows that precedent — no new runner double.
```

### What breaks and what does not

```text
Breaks: nothing by default. New ops and reasons are additive; existing PlannedQuery
shapes still plan identically. Two deliberate contract deltas, both same-commit:
template goldens that pin exact SQL text, and the timeout-budget test if per-source
cost changes (it asserts the formula at test_c06_diagnostics.py:296-302).
Does not break: guardrails (validate_select_only textually unchanged), bank schema
and cap, grant refusal semantics, fail-loud ROW doctrine (errors still raise,
never degrade to misses), DEFAULT_ORDER (ROW stays last).
```

### Cost and ceilings

```text
Unchanged ceilings govern: max_queries_per_pull 4, row_limit 100 (PK plans) and 20
(recency), max_bytes 262144, per-attempt timeout 30.0s times max_attempts 5 plus
60s slack (timeout_budget_for). New WINDOW and MAX strategies each cost one
planned query inside the existing per-pull budget — no new budget knob.
```

## Seam 3 — CONFIG snapshots (new persisted family)

### Current state

```text
Config parsing exists with no persistence and no evidence family: CodeConfigDocument
(path, text, profile) at src/inquest/code_intel/resources.py:323-330; parse_properties,
parse_yaml, order_configs base-first, merge_configs last-wins with redact_value
at resources.py:352-417; secret redaction at resources.py:17-21 and 345-349.
CheckoutCorpus carries configs ephemerally (src/inquest/runtime/checkout.py:33-43,
capture at checkout.py:66-138). No onboarding path merges configs: neither
operator org_capture nor routes_operator imports merge_configs or order_configs
(UNKNOWN as a merge owner — the decision below assigns one).
EvidenceSource is closed at five members (src/inquest/evidence/model.py:19-26).
Two order mirrors must move together: selector DEFAULT_ORDER
(src/inquest/evidence/selector.py:11-17) and gateway _consult_order
(src/inquest/evidence/gateway.py:39-51). The fanout collectors dict
(src/inquest/evidence/fanout.py:507-514) is exhaustive: requesting a family with
no collector raises instead of degrading, so the collector lands in the same commit.
```

### Callers, readers, writers

```text
Writer: new ConfigSnapshotService in src/inquest/runtime/ (beside the catalog
service at src/inquest/runtime/db.py:1404-1793), fed by read_checkout corpus
configs plus spring combine semantics (src/inquest/code_intel/spring/combine.py:50-77).
Reader 1: fanout _collect_config (new, mirroring _collect_catalog at fanout.py:304-368).
Reader 2: classifier CONFIG-diff input (pure function argument, no port).
Reader 3: operator golden comparison (diff endpoint or offline job — deferred).
Grant surface: new config.read grant checked per scope, mirroring per-family gates
(fanout.py:147-168 code pattern, gateway.py:122-131 row pattern).
```

### Tests that pin current behavior

```text
components/c05-code-intelligence/tests/test_c05_resources.py — parse, order, merge.
components/c05-code-intelligence/tests/test_c05_capabilities.py — registry golden
(config formats properties plus yaml, kinds config-key plus datasource).
tests/integration/test_db_mapping_scan.py:27-54 — merges corpus.configs in test only.
Evidence gateway tests pin the five-family order: test_c04_gateway.py:80,176 and
test_c04_fanout.py selector assertions. Compiler tests pin merge behavior for
table families (test_c02_compiler.py:45-76); CONFIG rows fall into the exact-ref
branch of _merge_key (compiler.py:28-32) with no compiler change.
```

### Migration and doubles

```text
Migration: new 0019 config_snapshot on the investigations chain, after the
in-flight 0018 table-failure ledger lands. Working tree is dirty (analyzer sweep
work uncommitted, git status 2026-11-11): 0019 is sequenced after that work
commits, never before. RLS tenant isolation plus backfill-none (new table starts
empty) plus TTL janitor mirroring the 90-day stats retention
(src/inquest/operator/config.py:47-48, poller.py:179, repositories.py:230-247).
Doubles: no config double exists (configs are built inline in tests). New
ScriptedConfigSnapshots plus assert_config_snapshot_port_contract in
tests/doubles/, mirroring PresetSnapshots (tests/doubles/catalog_ports.py:153-238).
```

### What breaks and what does not

```text
Breaks, all same-commit: EvidenceSource gains CONFIG (model.py:19-26);
DEFAULT_ORDER and _consult_order each gain one entry (CONFIG after CATALOG:
static snapshots before live systems); collectors dict gains _collect_config;
build_fanned_out_gateway log line (fanout.py:559) names the new family;
InMemoryEvidenceGateway wanted-set logic (gateway.py:92-101) accepts the new
value without code change but its tests pin the order tuple.
Does not break: existing five collectors, grant vocab (additive reason strings),
compiler (exact-ref branch covers CONFIG), ROW planner, bank schema.
```

### Cost and ceilings

```text
One snapshot row per tenant plus scope (golden scope keyed by channel plus market).
Payload cap 65536 bytes (capabilities scan precedent capabilities.py:29);
entry cap 2000 per snapshot; TTL 90 days with janitor delete, mirroring the
table-stats retention. Diff cost is linear in entry count over two sorted
snapshots. Capture reads the already-loaded checkout corpus — no new checkout sweep.
```

## Seam 4 — Ordered classifier (pure function in C02)

### Current state

```text
No classifier exists in src. The only orderings are infra taxonomies:
FailureKind timeout plus rate_limited plus auth_failed plus unavailable plus
not_configured; fanout miss reasons empty plus ungranted plus unconfigured plus
truncated. TurnLoopService._run_turn sequence is fixed: replay (loop.py:200-215),
budgets (loop.py:216-229), route (loop.py:232), evidence retrieve (loop.py:233-240),
remember pulls (loop.py:241-243), compile (loop.py:244-257), provider
(loop.py:258-277 with halt on typed failure), dispatch (loop.py:278-287) through
the closed-action table (loop.py:395-400). Claims gate on same-turn cited refs
(loop.py:711-798). TurnResult carries scope_hints, repo_hints, routing_strategy
(model.py:288-308); error_kind rides TurnRecord (model.py:311-326).
```

### Callers, readers, writers

```text
Writer: none yet. The classifier is a new pure function
classify(compiled, replay_outcome, config_diff) in src/inquest/reasoning/,
called once per turn between compile (loop.py:244-257) and prompt build
(loop.py:258-264). It writes nothing: no port, no store, no migration.
Readers of its output: the turn note (primary plus ranked alternates recorded),
and downstream claim context. No dispatcher change: the closed action table
(loop.py:395-400) is untouched.
```

### Tests that pin current behavior

```text
components/c02-reasoning/tests/test_c02_loop.py — budgets, replay, halt, dispatch,
claim gating, routing dual-row, blind continuation.
components/c02-reasoning/tests/test_c02_compiler.py — family collapse, casefold
merge, dedup, absences, limits.
tests/integration/test_reasoning_turn_live.py — six-turn live proof with replay
equality and provider call count 6.
tests/foundation/test_port_logging.py — turn requested and completed boundary pair.
New: pure-function unit table (strategy order, first-match-wins, tie records
alternates, explicit unknown with next_probe). No new doubles: scripted provider,
compiler, memory, and evidence already exist.
```

### What breaks and what does not

```text
Breaks: nothing structural. TurnResult gains an optional classification field;
replay equality must cover it (same input classifies identically — pure function,
so replay holds by construction). Turn-note text gains a classifier line;
log-assertion tests that pin exact note strings need same-commit updates.
Does not break: budgets, halt doctrine, dispatch table, claim gating, routing
persistence, provider contract.
```

## Cross-seam sequencing and dirty-tree constraint

```text
The working tree is dirty on 2026-11-11 (analyzer sweep work: routes, sweep,
oracle reflect, diagnostics, persistence models, doubles, migrations 0018 and
0019-metadata uncommitted). None of the triage work starts until that lands:
migration 0019 (config_snapshot) numbers after the committed 0018, and the
diagnostics extension rebases onto whatever diagnostics.py looks like then.
Build order inside this plan: branches first (unblocks nothing but informs the
classifier), planner extension second (replay rows feed the classifier),
CONFIG snapshot third (diff feeds the classifier), classifier last (consumes
the other three). Planner and CONFIG are independent of each other and may run
in parallel once branches land.
```

## Residual unknowns

```text
Flashback availability: DBA on leave. Design assumes no AS OF; a dormant as_of
field rides DiagnosticQuestion and the statement builder adds the wrapper later.
Oracle synonym and scope behavior for config-bearing schemas is UNKNOWN until
the scoped live capture runs. Drools .drl parsing, price-math verification,
CACHE and TRACE families, and the negative-evidence fact store are explicitly
out of this plan and stay UNKNOWN by decision, not by oversight.
```

## Live-estate proof behind this analysis

```text
uv run ruff check on model.py, selector.py, diagnostics.py: clean.
uv run pytest components/c06-runtime/tests/test_c06_diagnostics.py: 21 passed.
uv run pytest fanout plus compiler: 29 passed.
Dev estate 2026-11-11: pg healthy, es healthy, bao healthy (docker ps).
Full unit gate not run: the tree is dirty and integration is explicitly out of
the default gate per pyproject addopts. Integration rerun is a phase-exit
requirement, not a precondition of this analysis.
```
