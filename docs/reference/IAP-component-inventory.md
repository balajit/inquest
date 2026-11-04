# IAP Component Inventory — Files to Components

Status: working inventory. Every row is grounded in a per-file read
(docstring plus top-level classes/functions). Spot-checked claims are
marked [verified]; agent-read rows are otherwise taken as read, and the
limits of that method are stated at the end. If the code contradicts a
row, the row is wrong — fix the row, not the code.

## Method

Four parallel per-file reads covered `src/investigation_agent_platform`
(547 Python files, `__pycache__` excluded): application (167 files),
domain (98), infrastructure (~135), ports plus edge
(api, mcp, cli, harness, bootstrap, integrations, `main.py`). Each file
was read for its module docstring and top-level symbols; nothing below
is inferred from directory names alone. Structural claims (missing
`__init__.py` files, layering violations, duplicate logic, god files)
were re-verified directly and are marked [verified].

## Components — independent units with boundaries

A component here means: a unit with a clear boundary that could be built
as a library, a service, or embedded — inputs and outputs stated, data
owned, dependents named. Directory trees are NOT components; several
components below are currently scattered across 3–6 directories each,
which is the central structural finding of this inventory.

| ID | Component | Boundary (in → out) | Owns |
|----|-----------|---------------------|------|
| RUNTIME | Investigation Runtime | Scoped investigation + evidence view + budget → actions, hypotheses, verdict | Turn loop, planner, memory, forcing cascade, collection frontier |
| EVIDENCE | Evidence Provisioning | Evidence request + profile grants → qualified evidence rows | Gateway, provider selector, qualification, retrieval ledger |
| CODEINTEL | Code Intelligence | Repo checkout + symbol/query → symbols, call graphs, facts, ranked hits | Parsers, resolvers (Java/Python), BM25 recall, sidecar ingest |
| VERIFY | Verification & Proof | Claims + banked evidence → verified verdict / derivation certificates | Verification engine, proof kernel, checker, offline harness |
| FINDREP | Findings, Clustering & Reporting | Verified conclusions → clusters, aggregate reports | Finding lifecycle, clustering service, report builder/renderer |
| KNOW | Knowledge, Reference & Chat | Concluded runs + external docs + operator questions → artifacts, answers | Capture/retrieve/janitor, reference docs, chat service |
| TOPO | Topology & Correlation | Repos + runtime traces → ownership, attribution, correlation graph | Snapshots, attribution, correlation engine |
| INTAKE | Intake & Batch | Problem text / CSV batches → investigations / batch jobs | Intake validation, batch service, job kinds |
| CONT | Continuation (S7) | Prior run + exact-fetch params → follow-up results | Continuation derivation, workflows, exact-fetch |
| PROFONB | Profile & Onboarding | Repos, configs, operator input → DRAFT→ACTIVE profiles, grants | Profile schema, onboarding lifecycle, probes, generators, advisory agent |
| PERSIST | Persistence & Tenancy | Domain aggregates → durable rows under RLS | Repositories, ORM models, retention, idempotency, quotas |
| ORCH | Temporal Orchestration & Messaging | Intents → durable executions, events | Workflows, activity glue, schedules, outbox, Kafka |
| API | API Edge | HTTP → validated intents + views | Routers, schemas, auth, rate limits |
| MCP | MCP Edge | Agent tool calls → scoped investigation operations | Server, tools, MCP schemas |
| LLM | LLM Gateway | Prompt + model policy → completions / streams + cost | Provider adapters, factory, recovery, pricing |
| SEC | Security & Policy | Action + profile + content → allow/deny, redacted content | Authorizers, capability policy, sanitizers, guards |
| SECRETS | Secrets Management | Connection reference → credential, fail-closed | Resolver chain, store adapters |
| OBS | Observability | Executions → spans, logs, metrics | Tracing, logging pipeline, telemetry |
| CONFIG | Configuration & Bootstrap | Env/files/secrets → settings, composed app | Layered config, composition roots, entrypoints |
| ARTIFACT | Artifacts & Extensions | Blobs + plugins → stored objects, capabilities | Artifact stores, plugin registries |
| OPSCLI | Operator Tooling | Operator intent → onboarding/profile HTTP calls | Onboarding CLI client |
| KERNEL | Shared Kernel (not a component) | Pure types only — no I/O, no dependents' logic | Exceptions, clocks, ids, cursors, events, entities |

## File inventory — application/ (167 files)

### application/acceptance

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for acceptance contracts. | VERIFY |
| `wp09.py` | WP-09 scenario registry plus result/summarize helpers. | VERIFY |

### application/analysis

| File | Core functionality | Component |
|------|--------------------|-----------|
| `failure.py` | Analyzer failure vocabulary mapping exceptions to UNRESOLVED payloads. | CODEINTEL |
| `grammar.py` | Loads, caches and identifies tree-sitter grammars for Java/Python analyzers. | CODEINTEL |
| `java_field_facts.py` | Deprecated re-export shim; implementation moved to `analysis/java/field_facts.py`. [verified] | CODEINTEL |
| `limitations.py` | LimitationCode enum and classifier for analyzer limitation codes. | CODEINTEL |
| `repository_analyzer.py` | Validates/dedups Stage-1 sidecar JSON and exposes store-query helpers. | CODEINTEL |
| `subjects.py` | Shared subject matcher (exact or dot-boundary suffix) for analyzers/verifier. | CODEINTEL |
| `summary.py` | Reduces analyzer payloads to scalar status/limitation counts for Temporal history. | CODEINTEL |
| `sync_merge.py` | Deterministic idempotent per-repo graph rebuild merge with diff support. | CODEINTEL |

### application/analysis/java

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-export aggregator for deterministic Java fact-resolution layers. | CODEINTEL |
| `_parse.py` | Shared tree-sitter Java parse/query/node-text and scope helpers. | CODEINTEL |
| `_provenance.py` | Gates for revision-pinned range source reads with contiguous-line validation. | CODEINTEL |
| `boundary_facts.py` | Resolves declared DI/config bindings in-window as CONFIGURATION_FACT, fail-closed. | CODEINTEL |
| `dataflow.py` | Reaching definitions / definite assignment for one local/param in-window. | CODEINTEL |
| `expressions.py` | Side-effect-free Java constant evaluation under JLS wrap/shift/ternary semantics. | CODEINTEL |
| `field_facts.py` | Resolves Java field initializer / language defaults as versioned V2 facts. | CODEINTEL |
| `flow_facts.py` | Reports branch/return/exception paths and mutations as flow/effect facts. | CODEINTEL |
| `init_facts.py` | Models static-init vs construction traces with SemanticStage and this() handling. | CODEINTEL |
| `literals.py` | Total-function JLS literal decoders (int/float/string/char/text-block). | CODEINTEL |
| `local_facts.py` | Resolves local/param initializers in enclosing method; missing stays UNRESOLVED. | CODEINTEL |
| `method_facts.py` | In-window call-target resolution via applicability phases plus most-specific pick. | CODEINTEL |
| `method_return_facts.py` | Guarded-return literals as V2 SOURCE_VALUE_FACT for java_fact_proof. | CODEINTEL |
| `model.py` | Builds frozen typed records (methods/fields/calls/dataflow) from one Java window. | CODEINTEL |
| `query.py` | Composable generator predicates over JavaModel for calls/methods/dataflow/barriers. | CODEINTEL |
| `type_facts.py` | Declared types and generics/lambda/record/pattern shapes as semantic facts. | CODEINTEL |
| `window_facts.py` | Bank-time enumeration of guarded returns / field values plus unmodeled markers. | CODEINTEL |
| `window_result.py` | Typed WindowStatus / WindowAnalysis result for window enumeration. | CODEINTEL |

### application/analysis/java/data

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for versioned Java analysis data resources. | CODEINTEL |

### application/analysis/python

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-export aggregator for Python fact-resolution layers. | CODEINTEL |
| `_parse.py` | Shared tree-sitter Python parse/node-text/walk and scope helpers. | CODEINTEL |
| `_provenance.py` | Revision-pinned range source gates for Python, mirroring Java provenance. | CODEINTEL |
| `class_facts.py` | Python class/instance attribute declaration vs lookup vs mutation. | CODEINTEL |
| `config.py` | Declared config defaults (os.getenv etc.) without proving runtime values. | CODEINTEL |
| `control.py` | Write-sites / control paths inventory as PARTIAL leads with line spans. | CODEINTEL |
| `dispatch.py` | Selects Python resolver chain from GET_CODE params; tiers PARTIAL over UNRESOLVED. | CODEINTEL |
| `expressions.py` | Side-effect-free Python constant evaluation over literals/operators/collections. | CODEINTEL |
| `framework_facts.py` | Dataclass/Pydantic declared defaults without executing factories. | CODEINTEL |
| `imports.py` | Import alias → module path resolution; conditional/star yield PARTIAL. | CODEINTEL |
| `literals.py` | Total-function decoders for Python int/float/string spellings and name checks. | CODEINTEL |
| `mro.py` | In-window C3 MRO and static method owner; never proves execution. | CODEINTEL |
| `repo_version.py` | Pinned-revision Python version from version files via injected reader. | CODEINTEL |
| `scope_facts.py` | Assignment / param-default resolution, range-pinned, rebinding/deletion tracked. | CODEINTEL |

### application/chat

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports for chat services, context builder and quota error. | KNOW |
| `chat_service.py` | Streams provider SSE turns, persists both sides, accounts tokens/cost. | KNOW |

### application/compression

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for agentic log-parsing/compression utilities. | EVIDENCE |
| `logparse.py` | App-agnostic log parse/filter/order/signature/dedup/merge for agent context. | EVIDENCE |

### application/correlation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker, no re-exports. | TOPO |
| `engine.py` | Ephemeral/probabilistic correlation engines over graph. | TOPO |

### application/evidence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker, no re-exports. | EVIDENCE |
| `code_recall.py` | Structural-first code recall with retrieval-only fuzzy fallback and orientation. | EVIDENCE |
| `divergence.py` | Pure diff of expected vs actual payloads and field-assertion evaluation. | EVIDENCE |
| `gateway.py` | Async evidence gateway with dedup/compression and retry/ownership guards. | EVIDENCE |
| `journey.py` | Groups flat log/trace rows into ordered session to tracking-ID spine. | EVIDENCE |
| `retrieval_ledger.py` | Per-claim retrieval attempts/outcomes; derives re-retrieval directives. | EVIDENCE |
| `selector.py` | Selects evidence provider with tracing and provider-not-configured handling. | EVIDENCE |
| `stackframes.py` | Parses Python tracebacks and Java stacktraces into generic frame dicts. | EVIDENCE |

### application/extensions

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for extension registries and capability discovery. | ARTIFACT |
| `capabilities.py` | Builds authenticated /capabilities payload from manifests plus pinned MCP tools. | ARTIFACT |
| `registries.py` | Typed platform-only plugin registries with contract-range checks and redaction. | ARTIFACT |

### application/finding

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for finding application services. | FINDREP |
| `clustering_service.py` | Batched LLM finding-to-cluster assignment with UNASSIGNED fallback and quotas. | FINDREP |

### application/intake

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports bulk intake service, validation and CSV adapter. | INTAKE |
| `batch_service.py` | Validates batch records pre-dispatch; persists batch job/records atomically. | INTAKE |
| `csv_adapter.py` | Parses CSV text into validated BatchIntakeRecord rows via field mapping. | INTAKE |
| `job_kinds.py` | Background-job descriptor/manifest and plugin registration for bulk intake. | INTAKE |

### application/investigation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker, no re-exports. | RUNTIME |
| `action_policy.py` | Frozen shadow policy ranking admissible actions; workflow never calls it. [verified] | RUNTIME |
| `claim_identity.py` | Canonicalizes claim targets; stamps stable identity_key hashes; pure. | RUNTIME |
| `claim_shape.py` | Classifies statements as source-value claims for typed formulation. | RUNTIME |
| `composition.py` | Bundles transport-independent investigation services for MCP/REST/CLI/workers. | RUNTIME |
| `context.py` | Trusted tenant/investigation scope from auth infra; fail-closed ownership check. | RUNTIME |
| `context_compiler.py` | Compiles budgeted model-visible context with per-section caps over durable state. | RUNTIME |
| `continuation.py` | Pure S7 continuation param derivation and idempotency-key helpers. | CONT |
| `cross_claim.py` | Cross-group claim conflict checks within one hypothesis; pure. | VERIFY |
| `disposition.py` | Deterministic pre-run disposition against similar past runs with reverify support. | RUNTIME |
| `evidence_detail.py` | Resolves platform evidence ID via identity mapping; re-fetches/sanitizes record. | VERIFY |
| `memory.py` | InvestigationMemory / OpenInvestigationQuestion models. | RUNTIME |
| `planner.py` | InvestigationPlan / Step models and planner types. | RUNTIME |
| `reasoning.py` | Reasoning coordinator formatting evidence context and driving LLM decisions. | RUNTIME |
| `replay.py` | Replays recorded histories through shadow policy measuring divergence; pure. | RUNTIME |
| `runtime_evidence.py` | Bounded runtime evidence search merging trusted context with agent request. | RUNTIME |
| `services.py` | CRUD/lifecycle services for investigations: create/get/resume/cancel/execute/conclude. | RUNTIME |
| `shadow_capture.py` | Per-turn PlannerSnapshot builder replaying shadow policy for operator ledger. | RUNTIME |
| `trace_investigation.py` | Trace-centered investigation via gateway deriving bounded code/SQL/table view. | RUNTIME |
| `validator.py` | Validates investigation actions/limits with traversal and root-confinement checks. | RUNTIME |
| `verdict_statement.py` | Assembles verdict statement from verified claim groups; neutral fallback. | VERIFY |
| `verification.py` | Hypothesis ranking/verification engine with claim gaps, repairs, ConclusionGate. | VERIFY |

### application/knowledge

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for knowledge intake/capture/retrieval services. | KNOW |
| `capture.py` | Distills concluded investigation state into write-once envelopes; never fails run. | KNOW |
| `intake.py` | Code-fingerprint merge-or-fork error intake creating or annotating investigations. | KNOW |
| `janitor.py` | Sweeps TTL-expired artifacts to EXPIRED with optional conditional re-verification. | KNOW |
| `retrieve.py` | Validity-gated retrieval returning only ACTIVE artifacts with re-verify/quarantine. | KNOW |
| `sharing.py` | Cross-tenant opt-in gate; true only when newest ACTIVE profile opts in. | KNOW |

### application/onboarding

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports onboarding intake contracts and services. | PROFONB |
| `activities.py` | Temporal dispatch activities touching control state (verify/heartbeat/terminal). | PROFONB |
| `adapters.py` | Request-scoped adapters with 4-stage probes returning typed ProbeEvidence. | PROFONB |
| `authorization.py` | Capability vocabulary plus pure/scoped authorization policy for onboarding. | PROFONB |
| `catalog.py` | Versioned capability catalog declaring owner/auth/lifecycle/probe/deletion. | PROFONB |
| `cleanup.py` | Deletion preview/approval/purge/status service with atomic approval consumption. | PROFONB |
| `deletion.py` | Versioned deletion registries/manifests and canonical approval payload contracts. | PROFONB |
| `deletion_activities.py` | Deterministic deletion purge workflow plus idempotent purge activities. | PROFONB |
| `dispatch_ports.py` | Frozen workflow boundary ports (start/lookup) with no dispatcher behavior. | PROFONB |
| `dispatcher.py` | Claims due dispatches starting one workflow each; reconciler repairs stuck states. | PROFONB |
| `intake.py` | Strict versioned intake pydantic schemas for tenants/repos/sources/secrets. | PROFONB |
| `readiness.py` | Per-revision readiness requiring fresh scoped VERIFIED probe evidence. | PROFONB |
| `service.py` | Composes intake/DRAFT/accept/lifecycle/readiness into REST/CLI operations. | PROFONB |
| `steps.py` | Step-ledger vocabulary reading dispatch rows plus audit tables as ordered steps. | PROFONB |
| `store_adapters.py` | Deletion store enumerate/plan/apply/verify adapters with in-memory samples. | PROFONB |
| `telemetry_verification.py` | Proves tenant telemetry serves via routed search/filters/home-endpoint checks. | PROFONB |
| `workflows.py` | Thin deterministic dispatch lifecycle workflow delegating writes to activities. | PROFONB |

### application/onboarding_agent

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker describing read-only advisory layout; holds no write handles. | PROFONB |

### application/onboarding_agent/agent

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker summarizing three pure invocation contracts. | PROFONB |
| `analysis.py` | Pure coverage assembly from pinned snapshot/sniffers/registry; caller assigns IDs. | PROFONB |
| `questions.py` | Lookup-only cited answers from validated report; unknowns return resolving probe. | PROFONB |
| `watchdog.py` | Pure ranked watchdog diagnosis from supplied snapshot; never remediates. | PROFONB |

### application/onboarding_agent/contracts

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports dependency-free pydantic contract shapes. | PROFONB |
| `coverage.py` | CoverageReport shapes with per-claim confidence and evidence pointers. | PROFONB |
| `guidance.py` | CoverageQuestion/CitedAnswer shapes with evidence-pointer citation discipline. | PROFONB |
| `linkage.py` | Canonical JSON hashing/idempotency for reports; rejects floats. | PROFONB |
| `registry.py` | Read-only support-registry shapes with closed strategy vocabulary. | PROFONB |
| `schemas.py` | Renders pinned JSON schemas from authoritative pydantic models; drift-tested. | PROFONB |
| `sniffer.py` | Deterministic sniffer output shapes (census/build/CI/deps/hygiene). | PROFONB |
| `watchdog.py` | Watchdog snapshot/diagnosis shapes with caller-supplied clock for determinism. | PROFONB |

### application/profile

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker, no re-exports. | PROFONB |
| `expectations.py` | Derives attribute expectations from OpenAPI schemas; merges operator YAML. | PROFONB |
| `relationships.py` | Merges FK edges/domain hubs with operator augmentations; materializes templates. | PROFONB |

### application/proof

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker noting test-only proof commit services, no production callers. | VERIFY |
| `kernel_conclude_wiring.py` | Flag-gated shadow/enforcing conclude tap evaluating guarded promotion per claim. | VERIFY |
| `publication_commit_service.py` | Test-only transactional publication commit with re-validation and projection. | VERIFY |

### application/reference

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports reference-docs job kinds and plugin registration. | KNOW |
| `job_kinds.py` | Background-job descriptor/manifest and plugin registration for docs reindex. | KNOW |
| `reference_service.py` | Scope-aware search/index/status over platform chunks with lexical/vector fusion. | KNOW |

### application/reporting

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports aggregate reporting services and job kinds. | FINDREP |
| `aggregate_service.py` | Deterministic aggregate-report builder consuming cluster taxonomy verbatim. | FINDREP |
| `artifacts.py` | Tenant-digest artifact key layout plus store/read/list helpers for reports. | FINDREP |
| `job_kinds.py` | Background-job descriptor/manifest and plugin registration for reports. | FINDREP |

### application/security

| File | Core functionality | Component |
|------|--------------------|-----------|
| `capability_steering.py` | Computes unavailable-action snapshot where I/O allowed; downstream fail-closed. | SEC |

### application/topology

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker for Layer 3 topology bounded context. | TOPO |
| `attribution.py` | Combines static topology with runtime boundary evidence into provenanced Evidence. | TOPO |
| `pinned_revisions.py` | PinnedRevisionsPort pinning only revisions already stored as attribution evidence. | TOPO |
| `retention.py` | Classifies immutable topology snapshots for retention to bound Neo4j growth. | TOPO |

### application/worker

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Legacy standalone Temporal worker entrypoint; production uses bootstrap runner. | ORCH |
| `loop_budget.py` | Pure priced loop-budget arithmetic on workflow clock with verdict helpers. | RUNTIME |
| `opinion_only.py` | Shared opinion-only statement normalization/selection with cap/truncation. | RUNTIME |
| `reasoning_failure.py` | Stdlib-only reasoning-failure kinds/terminal reasons shared by workflow/activities. | RUNTIME |

### application/worker/activities

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-export shim preserving worker/activities import sites after split. | ORCH |
| `analytics.py` | Thin adapters delegating clustering/report/reindex jobs via AppContext. | ORCH |
| `batch.py` | Thin adapters for batch load/mark/resolve/cancel/summarize via AppContext. | ORCH |
| `common.py` | Shared activity helpers: limits, failure classification, telemetry, idempotency. | ORCH |
| `continuation.py` | S7 continuation execution/reasoning boundaries with correlation-ID handling. | CONT |
| `execution.py` | Adapters executing investigation actions with call-graph banking and fallback search. | RUNTIME |
| `fulfillment.py` | Adapters recording input requirements and promoting fulfillment evidence. | RUNTIME |
| `inputs.py` | Shared Temporal input/output dataclasses for create/reason/execute/verify/conclude. | ORCH |
| `knowledge.py` | Thin adapters retrieving/capturing/sweeping knowledge via AppContext. | ORCH |
| `lifecycle.py` | Adapters for checkpoint/transition/conclude/publish with denial and gap handling. | RUNTIME |
| `reasoning.py` | Adapters creating investigations, retrieving evidence, running reasoner. | ORCH |
| `topology.py` | Thin adapters collecting snapshots and projecting topology via AppContext. | ORCH |
| `verification.py` | Thin adapter verifying root cause via definition dispatch table. | ORCH |

### application/worker/workflows

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-export shim preserving worker/workflows import sites after split. | ORCH |
| `analytics.py` | Temporal workflows for finding clustering and aggregate reporting. | ORCH |
| `bulk_intake.py` | Temporal bulk-intake workflow dispatching children with continue-as-new support. | ORCH |
| `continuation.py` | Replay-safe S7 continuation and continuation-reasoning workflows. | CONT |
| `forcing.py` | Post-reason forcing cascade deciding pivots/requeries/replans/smallest-fetch orders. | RUNTIME |
| `indexing.py` | Temporal workflow indexing reference docs. | ORCH |
| `maintenance.py` | Temporal maintenance workflows for janitor, snapshot retention, projection. | ORCH |
| `run_investigation.py` | Main Temporal investigation loop workflow with resample accounting. | ORCH |

## File inventory — domain/ (98 files)

### domain/analysis

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker describing content-addressed analyzer outputs and hub ranking. | CODEINTEL |
| `associations.py` | Per-tenant symptom-hub association records with weights, reinforcement, pruning. | CODEINTEL |
| `content_keys.py` | Deterministic SHA-256 content and result-key helpers for normalized file bytes. | CODEINTEL |
| `cross_repo.py` | Pure traversals over resolved edges: blast radius, depth, fanout, platform risks. | CODEINTEL |
| `customer_context.py` | Assembles standing profile, session trail, hub mapping with mismatch detection. | CODEINTEL |
| `db_extractor.py` | Dialect-routed catalog SQL builders plus fingerprint gating rebuilds; no DB I/O. | CODEINTEL |
| `hub_memory.py` | Pure hub lookup, orientation block, and membership corroboration for reason loop. | CODEINTEL |
| `hub_ranking.py` | Scores DB tables and code classes into hubs, with witness merge of DB/code. | CODEINTEL |
| `question_shape.py` | Pure classifier labeling question shape to steer evidence-family choice. | RUNTIME |
| `sidecar_v1.py` | Pydantic shapes for analyzer v1 sidecar records: files, symbols, endpoints, edges. | CODEINTEL |

### domain/code

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty package marker. | CODEINTEL |
| `lines.py` | Splits source text into lines matching git/IDE/tree-sitter row counting. | CODEINTEL |
| `models.py` | Code symbol, call-graph, exception-path, DB-operation models with dual resolutions. | CODEINTEL |

### domain/collection

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | RUNTIME |
| `evidence_state.py` | Derives evidence state from analyzer history stamps via pure cascade. | RUNTIME |
| `focus.py` | Extracts actionable focus points and detects pivot/refine shifts between turns. | RUNTIME |
| `frontier.py` | Retained best-first collect frontier with three-exit rule; no production caller. | RUNTIME |
| `work_orders.py` | Typed reason work orders with cost estimates translated into frontier seeds. | RUNTIME |

### domain/common

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | KERNEL |
| `background_job.py` | Generic async work tracking with Temporal-backed job lifecycle and progress events. | ORCH |
| `exceptions.py` | Unified domain exception hierarchy (validation, guardrails, providers, topology). | KERNEL |
| `extension.py` | Plugin manifests, registries, versions, secret references for future adapters. | ARTIFACT |
| `idempotency.py` | Maps (scope, operation, key) to scoped idempotency keys preserving legacy keys. | PERSIST |
| `keys.py` | Joins key parts unambiguously to avoid delimiter collisions on tenant IDs. | KERNEL |
| `lifecycle.py` | Resource lifecycle states, retention policies, audit events, cutoff calculation. | PERSIST |
| `pagination.py` | HMAC-signed opaque cursor envelopes carrying sort and tiebreaker. | KERNEL |
| `provenance.py` | Immutable provenance records linked into payloads for reproducibility. | KERNEL |
| `quotas.py` | Tenant/application fairness quota policies with 429/413 signaling contracts. | PERSIST |
| `schedules.py` | Temporal schedule descriptors and workflow-history size-limit policies. | ORCH |
| `utils.py` | Clock abstractions, UUID generation, canonical JSON, execution-hash helpers. | KERNEL |

### domain/continuation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports S7 continuation contracts and version constants. | CONT |
| `models.py` | Immutable records for exact S7 continuation fetches with lease and attempts. | CONT |

### domain/correlation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | TOPO |
| `models.py` | Correlation graph, nodes, edges, temporal rules, and graph container. | TOPO |

### domain/entity

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | KERNEL |
| `models.py` | System and business entity types with InvestigationEntity model. | KERNEL |

### domain/events

| File | Core functionality | Component |
|------|--------------------|-----------|
| `base.py` | Tenant-scoped domain events with correlation/causation for investigation lifecycle. (No `__init__.py` in this directory. [verified]) | KERNEL |

### domain/evidence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | EVIDENCE |
| `completeness.py` | Explicit bounded-retrieval completeness contract distinguishing empty vs truncated. | EVIDENCE |
| `models.py` | Evidence types, relationships, redaction, references, and log exemplars. | EVIDENCE |
| `providers.py` | Deprecated placeholder; canonical contracts relocated to ports/evidence. [verified] | EVIDENCE |
| `qualification.py` | Version-pinned shape-aware readiness checks for code/history/runtime/state rows. | EVIDENCE |
| `requests.py` | Validated evidence request models with traversal guardrails. Imports the application validator — domain depends on application here (layering inversion, see findings). [verified] | EVIDENCE |
| `telemetry.py` | Derived trace facts retaining source evidence IDs without asserting execution. | EVIDENCE |

### domain/finding

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | FINDREP |
| `clustering.py` | Finding clusters with normalized assignment history; unplaceable goes UNASSIGNED. | FINDREP |
| `models.py` | Findings, terminal conclusions, handoffs, gap-fetch pricing, and rewrite rules. | FINDREP |

### domain/hypothesis

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | RUNTIME |
| `models.py` | Hypotheses with claim kinds/targets, assessments, and causal steps. | RUNTIME |
| `templates.py` | Dormant-activation templates instantiating suspect paths with costed assumptions. | RUNTIME |

### domain/intake

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports bulk-intake batch domain contracts. | INTAKE |
| `batch.py` | Bulk intake batches as background jobs with per-record state and resume. | INTAKE |

### domain/investigation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | RUNTIME |
| `chat.py` | Durable conversational sessions, messages, suggestion and streaming envelopes. | KNOW |
| `forcing_rules.py` | Pure forcing-rule vocabulary, counters, history/telemetry stamps for cascade. | RUNTIME |
| `input_requirements.py` | Workflow-blocked-on-caller-data requirements with compare-and-set fill. | RUNTIME |
| `loop_version.py` | Pinned loop-semantics version routing on metadata; in-flight rows keep old rules. | RUNTIME |
| `models.py` | Investigation aggregate, actions, limits, anchors, results, runtime state. | RUNTIME |
| `pivot_cap_review.py` | Pure cap-verdict evaluator turning run telemetry rows into pivot decisions. | RUNTIME |

### domain/knowledge

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker describing envelopes, sessions, fingerprints, validity. | KNOW |
| `fingerprint.py` | Tenant-agnostic code-issue fingerprints from static fields only. | KNOW |
| `models.py` | Knowledge artifact envelopes, sessions, views, contexts, validity contracts. | KNOW |

### domain/observability

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for observability source-mapping models. | EVIDENCE |
| `mapping.py` | Per-source Elastic field contracts with severity, tenancy, sort, code mappings. | EVIDENCE |

### domain/profile

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | PROFONB |
| `capability_lint.py` | Lints profiles for claim kinds whose acquiring actions are all unavailable. | SEC |
| `capability_policy.py` | Maps actions to evidence/capability gates; single source for auth checks. | SEC |
| `models.py` | Canonical application-profile schema: services, datasources, expectations. | PROFONB |
| `scope.py` | Repo-qualified tenant source-boundary classification (in/external/unknown). | PROFONB |

### domain/proof

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty package marker. | VERIFY |
| `canonical.py` | Deterministic canonicalization and four identity digests; fail-closed. | VERIFY |
| `certificate.py` | Derives and independently checks derivation certificates. | VERIFY |
| `checker_semantics.py` | Re-derives semantic verdicts from certificates/artifacts, independent of producers. | VERIFY |
| `composition.py` | Composes conjunction/alternative derivations; computes invalidation closure. | VERIFY |
| `definition_dispatch.py` | Two-stage definition authorization with reviewed rows. | VERIFY |
| `definition_observation.py` | Bound source-range definition observation records with content-hashed IDs. | VERIFY |
| `definition_shadow.py` | Phase-0 shadow definition bundle assembly, evaluation, telemetry projection. | VERIFY |
| `dispatch.py` | Profile-revision dispatch table and six-check edge-use authorization predicate. | VERIFY |
| `edge_observation.py` | Typed call-edge observation records with content-hashed IDs and adjudication. | VERIFY |
| `evaluation.py` | Evaluate(C,E,R,M) binding proposition, manifest, rules, model config. | VERIFY |
| `manifest.py` | Frozen content-addressed evidence manifests with coverage and digest binding. | VERIFY |
| `obligations.py` | Derivation-bound promotion obligations with guarded promotion entrypoint. | VERIFY |
| `outcomes.py` | Shared closed CheckerOutcome vocabulary split out from certificate module. | VERIFY |
| `premises.py` | Strict frozen premise record models forming semantic boundary. | VERIFY |
| `publication.py` | Atomic publication decision enforcing linearization checklist in order. | VERIFY |
| `rules.py` | Closed typed rule registry with semantic validators and rule-for-kind routing. | VERIFY |
| `second_path.py` | Second independent validator re-implementing five rule semantics disjointly. | VERIFY |
| `validator_fingerprints.py` | Pins source bytes of semantic-boundary modules to detect validator drift. | VERIFY |

### domain/provenance

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty package marker. | KERNEL |
| `models.py` | Source locations, query fingerprints, provenance, and freshness models. | KERNEL |

### domain/reference

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports reference-document domain contracts. | KNOW |
| `documents.py` | Versioned external-doc fetch specs, hashed chunks, blue/green index generations. | KNOW |

### domain/reporting

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports aggregate-report domain contracts. | FINDREP |
| `aggregate.py` | Versioned aggregate reports binding taxonomy revision, counts, renderer, digests. | FINDREP |

### domain/timeline

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | RUNTIME |
| `models.py` | Chronological timeline events with typed event vocabulary. | RUNTIME |

### domain/topology

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker describing Layer-3 organizational and static-code topology. | TOPO |
| `models.py` | Tenant-scoped org/code topology identities, edges, snapshots, attribution results. | TOPO |

## File inventory — infrastructure/ (~135 files)

### infrastructure/artifacts

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: artifact storage adapters. | ARTIFACT |
| `keys.py` | Builds tenant/app-scoped object keys; rejects absolute/`..` segments. | ARTIFACT |
| `local_store.py` | Resolved-root-confined local artifact adapter for development. | ARTIFACT |
| `s3_store.py` | S3-compatible adapter via minio; threaded I/O, lazy bucket, clamped URLs. | ARTIFACT |

### infrastructure/configuration

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: package initialization. | CONFIG |
| `config.py` | Config models plus strongly-typed env/YAML loaders for all subsystems. | CONFIG |
| `layers.py` | Hierarchical loading: defaults < `.env*` < YAML < runtime env < secrets. | CONFIG |
| `mapping_registry.py` | Loads operator YAML observability mappings; resolves `mapping_source_id`. | CONFIG |

### infrastructure/correlation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | TOPO |
| `repository.py` | PostgreSQL correlation relationship repository for evidence graph traversal. | TOPO |

### infrastructure/evidence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | EVIDENCE |
| `mcp.py` | MCP evidence adapter; normalizes server params and expands env refs. | EVIDENCE |
| `mcp_connections.py` | Derives MCP server entries from Spring datasource JDBC URLs, no passwords. | EVIDENCE |
| `security.py` | Evidence sanitizer redacting secrets/PII plus query safety policy enforcement. | SEC |

### infrastructure/evidence/api

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: sandboxed API probing. | EVIDENCE |
| `probe_adapter.py` | Sandboxed HTTP prober; profile-allowlisted endpoints/methods, no redirects. | EVIDENCE |

### infrastructure/evidence/code

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | CODEINTEL |
| `bm25_search.py` | Generic offline BM25 ranking wrapper using code-aware tokenization. | CODEINTEL |
| `codeowners.py` | CODEOWNERS team-ownership lookup; lowest-confidence tier with path guards. | CODEINTEL |
| `git.py` | PyGit2 adapter retrieving git repository code evidence and history. | CODEINTEL |
| `graphify_adapter.py` | Builds Rustworkx graph from TreeSitter symbols for Graphify use. | CODEINTEL |
| `intelligence.py` | Tree-sitter/Rustworkx code-intelligence provider over CodeProfile roots. | CODEINTEL |
| `micro.py` | On-demand micro-tier symbol resolution parsing working-tree file with caps. | CODEINTEL |
| `parser.py` | Tree-sitter symbol parser with size/depth caps; emits CodeSymbol outcomes. | CODEINTEL |
| `pipeline.py` | Codebase graph pipeline combining parser, intelligence, and SQL schema. | CODEINTEL |
| `ranking.py` | Deterministic hit ranking: tier buckets first, BM25 within tier, path tiebreak. | CODEINTEL |
| `tokenizer.py` | Identifier-aware tokenization splitting code identifiers for BM25 search. | CODEINTEL |

### infrastructure/evidence/datasources

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports registry: profile-driven datasource resolution. | EVIDENCE |
| `registry.py` | Resolves (tenant, app, datasource) to cached SELECT-only state adapters. | EVIDENCE |

### infrastructure/evidence/logs

| File | Core functionality | Component |
|------|--------------------|-----------|
| `elastic_bridge.py` | Compatibility facade delegating to TraceTelemetryExtractor with same semantics. | EVIDENCE |
| `file_provider.py` | File-backed log evidence provider reading profile-declared log files. | EVIDENCE |
| `trace_telemetry.py` | Extracts code locations, SQL, table refs from runtime evidence with provenance. | EVIDENCE |

### infrastructure/evidence/runtime

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | EVIDENCE |
| `cursor.py` | Signed query-bound pagination cursor codec with fingerprint and expiry. | EVIDENCE |
| `elastic.py` | Thin Elastic adapter orchestrating cursor/query/validation/projection modules. | EVIDENCE |
| `field_resolver.py` | Pure field resolution against operator mappings; no I/O, no merging. | EVIDENCE |
| `projection.py` | Projects Elastic hits to domain evidence via allowlist with redaction/caps. | EVIDENCE |
| `query.py` | Builds fingerprint-bound Elasticsearch query bodies from requests. | EVIDENCE |
| `tenant_telemetry.py` | Loads per-tenant ES endpoints from operator scope with env overrides/routing. | EVIDENCE |
| `validation.py` | Re-validates tenant/index/keyword/service inputs against provider ceilings. | EVIDENCE |

### infrastructure/evidence/schema

| File | Core functionality | Component |
|------|--------------------|-----------|
| `sql.py` | Parses static SQL DDL files into table/column/foreign-key metadata. | CODEINTEL |

### infrastructure/evidence/state

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | EVIDENCE |
| `oracle.py` | SELECT-only Oracle state adapter with sqlglot template validation. | EVIDENCE |
| `postgres.py` | SELECT-only Postgres adapter mirroring Oracle template/table-gating discipline. | EVIDENCE |

### infrastructure/knowledge

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: Mem0 store plus Graphiti temporal adapters. | KNOW |
| `context_cache.py` | Knowledge context cache backends: in-memory dict and Redis. | KNOW |
| `graphiti_adapter.py` | Graphiti temporal adapter projecting episodes into shared Neo4j by group_id. | KNOW |
| `mem0_adapter.py` | Mem0 OSS adapter namespacing user/agent IDs per tenant on pgvector. | KNOW |

### infrastructure/messaging

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: package initialization. | ORCH |
| `faststream.py` | Kafka FastStream backbone publishing investigation-created events with envelopes. | ORCH |
| `job_fanout.py` | Job-progress fan-out with replica-unique consumer groups and idempotent hub. | ORCH |
| `outbox.py` | Transactional outbox persisted before broker publish; at-least-once delivery. | ORCH |

### infrastructure/observability

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: package initialization. | OBS |
| `job_telemetry.py` | Job/plugin telemetry helpers with bounded labels plus audit sink. | OBS |
| `telemetry.py` | OpenTelemetry instrumentation backing the observability port. | OBS |
| `temporal_interceptor.py` | Fail-open Temporal OTel bridging preserving replay determinism. | OBS |
| `tracing.py` | Shared `@traced` decorator emitting standardized spans with outcome attributes. | OBS |

### infrastructure/persistence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: package initialization. | PERSIST |
| `action_execution_repository.py` | Durable action-execution audit repository. | PERSIST |
| `background_job_repository.py` | Background-job repository with optimistic concurrency. | PERSIST |
| `batch_intake_repository.py` | Batch intake record repository. | PERSIST |
| `buffered.py` | Dev-only Postgres write-through with SQLite WAL fallback and replay flusher. | PERSIST |
| `chat_repository.py` | Chat session/message repository. | PERSIST |
| `checkpoint_repository.py` | Durable checkpoint repository. | PERSIST |
| `conclusion_unit_of_work.py` | One-transaction unit of work for hypothesis, finding, and conclusion. | PERSIST |
| `continuation_repository.py` | Persistence for S7 continuations and conclusion history. | PERSIST |
| `contradiction_repository.py` | Contradiction repository. | PERSIST |
| `evidence_repository.py` | SQLAlchemy evidence repository. | PERSIST |
| `finding_cluster_repository.py` | Finding-cluster repository. | PERSIST |
| `finding_repository.py` | Finding/conclusion repository. | PERSIST |
| `hypothesis_repository.py` | Hypothesis repository with optimistic concurrency. | PERSIST |
| `idempotency_repository.py` | Multi-replica idempotency store via `(tenant,key)` unique constraint. | PERSIST |
| `input_requirement_repository.py` | Input requirement/fulfillment repository. | PERSIST |
| `investigation_repository.py` | Investigation repository with OCC and child persistence. | PERSIST |
| `knowledge_repository.py` | Postgres knowledge repos: artifacts, sessions, code-issue index. | PERSIST |
| `log_exemplar_repository.py` | Log-exemplar (log-group) persistence repository. | PERSIST |
| `models.py` | Database ORM models mapping investigation aggregates to PostgreSQL (62 classes). [verified] | PERSIST |
| `onboarding_acceptance_repository.py` | Atomic DRAFT→QUEUED acceptance: CAS revision plus job/dispatch/audit rows. | PERSIST |
| `onboarding_coverage_repository.py` | Tenant-scoped idempotent filing for onboarding coverage reports. | PERSIST |
| `onboarding_deletion_repository.py` | Deletion registry, immutable manifests, one-shot approvals, outcomes. | PERSIST |
| `onboarding_dispatch_repository.py` | Atomic fenced claim and reconciliation ops for onboarding dispatches. | PERSIST |
| `onboarding_grant_repository.py` | Tenant-scoped grant reads and platform-grant resolution. | PERSIST |
| `onboarding_probe_repository.py` | Probe evidence pinned to revision/scope/versions plus readiness reports. | PERSIST |
| `onboarding_registry_repository.py` | Lifecycle transitions with epoch fencing. | PERSIST |
| `onboarding_request_repository.py` | Immutable onboarding DRAFT revision persistence per tenant. | PERSIST |
| `pg_guard.py` | Disposable-Postgres guard refusing migration/test traffic to shared DBs. | PERSIST |
| `profile_repository.py` | Application-profile store with immutable `(tenant,id,version)` revisions. | PERSIST |
| `proof_commit_repository.py` | Test-only Review Stage C1+C2 commit helpers in a single RLS transaction. | VERIFY |
| `quota_enforcer.py` | Quota enforcement via Postgres-atomic or in-memory adapters. | PERSIST |
| `reference_doc_repository.py` | Reference-document repository. | PERSIST |
| `retention.py` | Core-table retention purge driver operating only through repository ports. | PERSIST |
| `rls.py` | RLS helper setting `app.tenant_id` per transaction. | PERSIST |
| `role_guard.py` | Runtime role plus RLS coverage inspection. | PERSIST |
| `timeline_repository.py` | Timeline-event repository. | PERSIST |
| `transition_repository.py` | Durable investigation transition audit log. | PERSIST |

### infrastructure/reasoning

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports the `create_llm_gateway` factory. | LLM |
| `anthropic_adapter.py` | Anthropic LLMGateway with retries, rate-limit mapping, envelope policy. | LLM |
| `factory.py` | Provider-agnostic gateway factory enforcing model policy. | LLM |
| `json_recovery.py` | Gated fallback recovery for fence-wrapped/truncated LLM JSON output. | LLM |
| `openai_adapter.py` | OpenAI LLMGateway implementation with retries and error translation. | LLM |
| `pricing.py` | Versioned per-token pricing table with env overrides for cost estimates. | LLM |
| `streaming_adapters.py` | Streaming gateways closing provider stream on consumer stop; no re-retry. | LLM |

### infrastructure/reference

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports trusted reference-document fetchers. | KNOW |
| `fetchers.py` | Git/local/S3 reference fetchers with allowlists and size caps. | KNOW |

### infrastructure/reporting

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports HTML aggregate-report renderer. | FINDREP |
| `html_renderer.py` | Deterministic Jinja2 HTML renderer; autoescaped, CSP, no scripts. | FINDREP |

### infrastructure/sanitization

| File | Core functionality | Component |
|------|--------------------|-----------|
| `ingress.py` | Ingress sanitization pipeline producing sanitized evidence artifacts. | SEC |

### infrastructure/scheduling

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: Temporal schedule reconciliation. | ORCH |
| `reconciler.py` | Reconciles Temporal schedules from declarative descriptors. | ORCH |

### infrastructure/secrets

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: resolvers and store adapters (fail closed). | SECRETS |
| `resolver.py` | Env/store-backed resolvers plus connection-ref dispatch, fail-closed. | SECRETS |

### infrastructure/secrets/stores

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: secret store adapters (fail closed, never log values). | SECRETS |
| `aws.py` | AWS Secrets Manager adapter; unconfigured fail-closed extension seam. | SECRETS |
| `azure.py` | Azure Key Vault adapter; unconfigured fail-closed extension seam. | SECRETS |
| `factory.py` | Selects secret-store provider from environment, fail-closed on unknown. | SECRETS |
| `gcp.py` | GCP Secret Manager adapter; unconfigured fail-closed extension seam. | SECRETS |
| `openbao.py` | OpenBao KV store over HTTP; fail-closed, values never logged. | SECRETS |

### infrastructure/security

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Empty marker. | SEC |
| `endpoint_guard.py` | Outbound SSRF guard: HTTPS-only, allowlist, rejects private/link-local IPs. | SEC |
| `oauth_bridge.py` | Token bridge adapting registry credential provider to per-tenant callables. | SEC |
| `oauth2_client_credentials.py` | RFC6749 client-credentials provider with scoped cache and 80% TTL refresh. | SEC |
| `profile_authorizer.py` | Profile-grounded action/capability authorization, fail-closed without profile. | SEC |
| `prompt.py` | Prompt-boundary formatting with structural instruction/evidence separation. | SEC |
| `static_token_provider.py` | Static-token provider for dev/tests via allowlisted env var. | SEC |

### infrastructure/telemetry

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: package initialization. | OBS |
| `logging.py` | JSON logging pipeline with OTel context and date-seq rotating files. | OBS |
| `story.py` | Sandbox-safe story primitives with config-resolved templates/caps/levels. | OBS |
| `story_config.py` | Story config loader (env > YAML > defaults); cached, never raises. | OBS |

### infrastructure/topology

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Marker: Layer 3 topology bounded-context adapters. | TOPO |
| `cognee_adapter.py` | Optional Cognee pilot behind flag; deterministic retrieval-only projection. | TOPO |
| `in_memory.py` | In-memory topology adapter for dev/tests using Neo4j-equivalent keys. | TOPO |
| `neo4j_adapter.py` | Neo4j adapter with tenant-scoped MATCH/MERGE and installed constraints. | TOPO |
| `ownership.py` | Derives git org from locator and domain from checkout path. | TOPO |
| `payload.py` | Deterministic Tree-sitter AST payload builder from local checkout. | TOPO |
| `profile_repository_registry.py` | Resolves CodeProfile to repository identity via profile store, fail-closed. | TOPO |
| `trace_hop.py` | Resolves single cross-service trace hop via evidence gateway only. | TOPO |

## File inventory — ports/, edge, entry (175 files)

### ports (root)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `protocols.py` | Aggregated re-export of canonical investigation trigger/context ports. | KERNEL |

### ports/artifacts

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports artifact storage port interfaces. | ARTIFACT |
| `store.py` | Tenant-scoped artifact storage port with logical-key-only contract. | ARTIFACT |

### ports/correlation

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker. | TOPO |
| `engine.py` | Deterministic correlation graph/result port protocols. | TOPO |

### ports/evidence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports evidence provider port protocols. | EVIDENCE |
| `api_probe.py` | Profile-scoped sandboxed HTTP probe request/result port. | EVIDENCE |
| `code.py` | Source code and code-intelligence provider port protocols. | CODEINTEL |
| `gateway.py` | Evidence gateway port protocol and query result envelopes. | EVIDENCE |
| `mapping.py` | Evidence-ID mapping lookup port for ownership-checked retrieval. | EVIDENCE |
| `runtime.py` | Runtime telemetry evidence provider port protocol. | EVIDENCE |
| `state.py` | Transactional database state evidence provider port protocol. | EVIDENCE |
| `store.py` | Tier-2 sanitized evidence payload offload port. | EVIDENCE |
| `trace.py` | Trace telemetry extraction/derivation port protocols. | EVIDENCE |

### ports/extension

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports plugin lifecycle and versioning ports. | ARTIFACT |
| `lifecycle.py` | Initialize/health/close contract for stateful plugin instances. | ARTIFACT |
| `versioning.py` | Persisted-payload schema upcasting with unknown-version error. | ARTIFACT |

### ports/knowledge

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for knowledge layer ports. | KNOW |
| `cache.py` | Opaque tenant-scoped TTL byte-store cache port. | KNOW |
| `embeddings.py` | Fixed-dimension text embedding provider port for rerank. | KNOW |
| `ports.py` | Knowledge store/session/capture/retrieval port protocols. | KNOW |

### ports/messaging

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports messaging event contracts. | ORCH |
| `publisher.py` | Outbound domain-event publishing port with topic helper. | ORCH |

### ports/observability

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports observability/tracing ports. | OBS |
| `telemetry.py` | Structured tracing port for spans, LLM calls, tool executions. | OBS |

### ports/persistence

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports persistence repository ports. | PERSIST |
| `repositories.py` | Tenant-aware persistence repository driven-port protocols. | PERSIST |

### ports/profile

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports profile registry port. | PROFONB |
| `registry.py` | Profile registration/retrieval/revision-control port. | PROFONB |

### ports/reasoning

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports reasoning decision contracts. | RUNTIME |
| `llm_gateway.py` | Provider-agnostic LLM completion gateway port. | LLM |
| `reasoner.py` | LLM reasoner port with structured decision/claim contracts. | RUNTIME |
| `streaming.py` | Streaming LLM gateway plus chat context builder ports. | LLM |

### ports/reference

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports reference-document ports. | KNOW |
| `documents.py` | Reference fetcher/document/chunk repository port protocols. | KNOW |

### ports/reporting

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports reporting ports. | FINDREP |
| `renderers.py` | Deterministic aggregate-report renderer port (escaped, no externals). | FINDREP |

### ports/scheduling

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports scheduling ports. | ORCH |
| `reconciler.py` | Declarative Temporal schedule provisioning/reconciliation port. | ORCH |

### ports/secrets

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for secrets error/port interfaces. | SECRETS |
| `resolver.py` | Secrets resolver port with fail-closed error contracts. | SECRETS |
| `store.py` | Secret store backend port with fail-closed error contract. | SECRETS |

### ports/security

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports security/policy ports. | SEC |
| `outbound_credentials.py` | Auto-refreshing outbound bearer-token provider port. | SEC |
| `quotas.py` | Atomic quota-check port before workflow dispatch. | SEC |
| `redactor.py` | Sanitizer/policy/authorizer/capability/safety port protocols. | SEC |

### ports/topology

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for Layer 3 topology ports. | TOPO |
| `ports.py` | Topology ingestion/repository/ownership/resolver port protocols. | TOPO |

### api (root)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Lazy re-export of `create_app` to avoid Temporal sandbox import breakage. | API |
| `app.py` | Builds FastAPI app with v1 routers, security, middleware, lifecycle bounds. | API |
| `dependencies.py` | In-memory AppContext/container plus ~20 InMemory* repo stubs for dev/CI composition root. [verified] | CONFIG |
| `dev_seed.py` | Seeds deterministic demo dataset into process-local stores when env-enabled. | CONFIG |
| `errors.py` | Maps domain exceptions to public triples; redacts secrets from logs. | API |
| `rate_limit.py` | Sliding-window per-tenant/principal/endpoint rate limiting with 429 handling. | API |
| `tenant.py` | Verifies JWT identity and derives tenant/principal FastAPI dependencies. | API |
| `validation.py` | NUL-byte rejection constant for API query validation. | API |

### api/v1

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports six v1 routers. | API |

### api/v1/routers (thin adapters over application services)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports seven v1 router modules. | API |
| `aggregate_reports.py` | Aggregate-report job start, latest/history fetch, retention purge endpoints. | API |
| `batch_intake.py` | Bulk ingestion create/status/cancel/retry/purge endpoints for batch workflows. | API |
| `capabilities.py` | Authenticated capability discovery listing ids and availability. | API |
| `chat.py` | Chat session CRUD plus SSE message streaming with quota guards. | API |
| `clusters.py` | Lists/gets finding clusters and triggers on-demand clustering runs. | API |
| `continuations.py` | Executes S7 continuation by ID and returns exact-fetch response. | API |
| `events.py` | Pause/resume/approve endpoints issuing Temporal signals with audit records. | API |
| `evidence.py` | Lists, shares, and fetches single normalized evidence items. | API |
| `health.py` | Liveness and readiness probes with dependency health checks. | API |
| `hypotheses.py` | Lists hypotheses for an investigation. | API |
| `integrations.py` | Verifies GitHub push webhooks and dispatches topology projection workflow. | API |
| `investigations.py` | Investigation CRUD plus start/retry/reprocess/cancel and findings reads. | API |
| `jobs.py` | Gets/lists/cancels background jobs and streams progress over WebSocket. | API |
| `knowledge.py` | Lists and searches tenant-scoped knowledge artifacts with redaction. | API |
| `onboarding.py` | Onboarding request/intake/lifecycle plus telemetry, readiness, deletion endpoints. | API |
| `profiles.py` | Profile CRUD with idempotency plus Spring/config derivation and drift checks. | API |
| `reference_docs.py` | Searches/lists reference sources and manages reindex/rollback/delete jobs. | API |
| `timeline.py` | Lists timeline entries for an investigation. | API |

### api/v1/schemas (view models mirroring domain models)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports shared list/cursor response envelopes. | API |
| `aggregate_reports.py` | Request/response models for aggregate-report job endpoints. | API |
| `batch_intake.py` | Request/response models for batch intake submission and status. | API |
| `capabilities.py` | Response model for capability discovery entries. | API |
| `chat.py` | Request/response models for chat sessions (JSON routes only). | API |
| `clusters.py` | Request/response models for cluster listing and clustering runs. | API |
| `continuations.py` | Response model for S7 continuation execution. | API |
| `deletion.py` | Typed preview/approval/status contracts for tenant deletion. | API |
| `envelopes.py` | Shared generic paginated list/cursor response envelopes. | API |
| `errors.py` | Single public error envelope with stable code and message. | API |
| `events.py` | Ack models for pause/resume/approve-action event routes. | API |
| `evidence.py` | Response models for single-evidence fetch and sharing links. | API |
| `health.py` | Response model for liveness/readiness health views. | API |
| `investigations.py` | Request/response models for investigation lifecycle and error intake. | API |
| `jobs.py` | Response models for background job detail and cancel ack. | API |
| `knowledge.py` | Response models for knowledge sessions with cross-tenant redaction. | API |
| `onboarding.py` | Typed onboarding intake/lifecycle/telemetry/readiness request/response contracts. | API |
| `profiles.py` | Sanitized profile view models excluding secrets and connection values. | API |
| `reference_docs.py` | Response models for reference source search/status/reindex operations. | API |

### mcp

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for agent-facing MCP investigation service. | MCP |
| `context.py` | Ambient transport-authenticated tenant/investigation context for tools. | MCP |
| `errors.py` | Maps internal failures to stable retryable MCP error envelopes. | MCP |
| `middleware.py` | Rejects unknown tool properties at protocol tier before dispatch. | MCP |
| `registry.py` | Registers investigation tools on server; contract-test anchor. | MCP |
| `server.py` | Builds stdio/HTTP MCP servers with JWT auth middleware and entrypoint. | MCP |

### mcp/schemas (third view layer over domain models, MCP-shaped)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports MCP output schemas. | MCP |
| `common.py` | Shared provenance/completeness/evidence projections hiding infra internals. | MCP |
| `evidence.py` | MCP output models for runtime evidence search and detail. | MCP |
| `reference.py` | MCP output projections for reference chunks without storage keys. | MCP |
| `trace.py` | MCP output models for trace code/SQL/table results with evidence links. | MCP |

### mcp/tools

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for MCP investigation tool handlers. | MCP |
| `evidence_detail.py` | Scoped single-evidence retrieval tool and its registration. | MCP |
| `reference_docs.py` | Investigation-scoped reference search tool and registration. | MCP |
| `runtime_evidence.py` | Runtime evidence search adapter plus registration. | MCP |
| `trace_investigation.py` | Trace investigation tool returning bounded code/SQL refs. | MCP |

### cli

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Package marker for thin onboarding operator CLI. | OPSCLI |
| `onboard.py` | Argparse CLI client issuing onboarding/lifecycle/profile HTTP calls. | OPSCLI |

### harness (offline run certification)

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports Stage C offline harness canonical helpers. | VERIFY |
| `canonical.py` | Strict JSON canonicalization and digest helpers for signing/verification. | VERIFY |
| `capture.py` | Computes envelope digests and verifies receipt chains/omissions. | VERIFY |
| `cli.py` | CLI to schema-gate and recompute report cases R1–R8. | VERIFY |
| `control.py` | Compares control vs shadow runs via match-tuple equality. | VERIFY |
| `freeze.py` | Validates freeze digests, keylists, Ed25519 signatures, provenance bindings. | VERIFY |
| `ledger.py` | In-memory run-set state transitions plus attempt/budget ledger. | VERIFY |
| `metrics.py` | Recomputes R1–R8 metrics from source records and verifies reports. | VERIFY |
| `registry.py` | Loads companion registry and validates records plus authority scans. | VERIFY |

### bootstrap

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Composes production AppContext wiring gateways, stores, topology deps. | CONFIG |
| `buffered_dev.py` | Probes Postgres and journals to SQLite WAL with flusher for dev. | CONFIG |
| `worker.py` | Builds app context and runs Temporal worker with schedule reconciliation. | ORCH |

### integrations/profile_gen

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports profile-gen discovery entrypoints. | PROFONB |
| `assembler.py` | Merges repo/config/overlay fragments into profile dicts with refresh. | PROFONB |
| `detect.py` | Scores build/marker files to detect repo framework type. | PROFONB |
| `generate.py` | Thin I/O shell orchestrating clone, walk, parse, and assemble. | PROFONB |
| `github.py` | Lists org repos and detects modules via REST with token precedence. | PROFONB |
| `identity.py` | Derives deterministic app IDs and parses repo refs (pure). | PROFONB |
| `parsers.py` | Regex extraction of Spring controllers, validations, clients, configs. | PROFONB |
| `precedence.py` | Merges config-server/files/defaults with override tracking (pure). | PROFONB |

### integrations/profile_gen/generators

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Registry resolving repo-type string to generator module. | PROFONB |
| `django.py` | Django generator stub returning empty interface shapes. | PROFONB |
| `flask.py` | Flask generator stub returning empty interface shapes. | PROFONB |
| `java_quarkus.py` | Extracts Quarkus JAX-RS resources, RestClient edges, config keys. | PROFONB |
| `java_spring.py` | Binds established Spring parsers behind generator interface. | PROFONB |
| `python_fastapi.py` | Extracts FastAPI routes, Pydantic constraints, HTTPX call sites. | PROFONB |

### integrations/spring_config

| File | Core functionality | Component |
|------|--------------------|-----------|
| `__init__.py` | Re-exports Spring Config Server client/derivation/errors. | PROFONB |
| `client.py` | OAuth2 HTTPS-only Spring Config client with bounded GET retries. | PROFONB |
| `derivation.py` | Pure Spring properties → DRAFT profile derivation without persisting values. | PROFONB |
| `exceptions.py` | Typed Config Server error hierarchy with stable codes. | PROFONB |
| `models.py` | Typed merged config evidence and tenant binding declarations. | PROFONB |
| `security.py` | Property allowlisting, sensitivity redaction, tenant import allowlists. | SEC |

### top level

| File | Core functionality | Component |
|------|--------------------|-----------|
| `main.py` | Entrypoint launching FastAPI gateway or Temporal worker by env. | CONFIG |

## Structural findings — where the code is not its structure

These are observed, not inferred: each item was verified by reading the
named files. They are the reason directory trees cannot be read as
components.

1. **Domain depends on application (layering inversion).** [verified]
   `domain/evidence/requests.py:9` imports
   `application.investigation.validator._has_traversal`. The inner layer
   reaches outward; the traversal guard cannot be reused without dragging
   the application layer with it.
2. **Two sources of action-selection truth.** [verified] `action_policy.py`
   is a frozen shadow policy the workflow explicitly never calls (module
   docstring), while `worker/workflows/forcing.py` implements the live
   post-reason cascade. Divergence between them is measured, not
   prevented.
3. **Claim logic lives in two homes.** `claim_identity.py`,
   `claim_shape.py`, `cross_claim.py` (application) vs `ClaimKind` /
   `ClaimTarget` and `CLAIM_ACQUIRING_ACTIONS` (domain/hypothesis,
   domain/finding). One concept, two vocabularies.
4. **Provenance modeled twice.** `domain/common/provenance.py`
   (`ProvenanceRecord`) vs `domain/provenance/models.py`
   (`EvidenceProvenance`, `QueryFingerprint`). Overlapping concern, split
   locations.
5. **Sanitization in two subtrees.** `infrastructure/evidence/security.py`
   (`SensitiveDataRedactor`) vs `infrastructure/sanitization/ingress.py`
   (`EvidenceIngressPipeline`). Two stages, different subtrees, no shared
   contract named between them.
6. **Two graph stores.** `infrastructure/correlation/repository.py`
   (Postgres relationships) vs `infrastructure/topology/`
   (Neo4j + in-memory). Graph concerns span relational and graph stores
   with no stated division rule.
7. **In-memory doubles inside the production tree.** [verified]
   `api/dependencies.py` (~20 `InMemory*` repositories), plus
   `topology/in_memory.py`, `InMemoryRateLimitStore`,
   `InMemoryStoreAdapter` (onboarding), `InMemoryKnowledgeContextCache`.
   Dev/CI seams ship in production code paths.
8. **Dev fallback duplicates all repository contracts.**
   `persistence/buffered.py` proxies every repository with SQLite WAL
   replay for dev — a parallel persistence implementation to maintain.
9. **Three view layers over the same models.** Domain models →
   `api/v1/schemas/` (19 files) → `mcp/schemas/` (5 files). Same
   concepts projected three times with no shared projection rules.
10. **God file.** [verified] `persistence/models.py` holds 62 ORM classes.
    Every aggregate's storage shape lives in one file.
11. **Inconsistent packaging.** [verified] No `__init__.py` in
    `domain/events/`, `application/analysis/`, or
    `application/security/` (namespace packages), while every sibling
    directory has one. Imports work, but tooling and packaging
    assumptions differ silently.
12. **Shims kept in-tree.** [verified] `java_field_facts.py` (re-export
    shim) and `domain/evidence/providers.py` (deprecation placeholder)
    keep dead import paths alive.
13. **Cost estimation in three places.** `reasoning/pricing.py` plus local
    `_estimate_cost` in both provider adapters.
14. **Validation mirrored.** `application/profile/expectations.py` mirrors a
    subset of `intake/batch_service.py` validation.
15. **MCP duplicates REST surface.** Four MCP tools overlap the router
    surface with separately maintained schemas.
16. **Workflow history as data bus.** `domain/collection/work_orders.py`
    rides Temporal history as its carrier — storage, transport, and audit
    in one mechanism.
17. **Three composition roots.** `bootstrap/__init__.py` (production),
    `application/investigation/composition.py` (investigation-scoped),
    `api/dependencies.py` (dev/CI with fakes). Wiring truth depends on
    which entrypoint ran.

## Verification and limits

Verified directly ([verified] above): file counts per area, the three
missing `__init__.py` files, the domain→application import, the 20
`InMemory*` classes, the 62 ORM classes, both deprecated shims, and the
shadow-policy-never-called docstring. Per-file functionality rows come
from module-docstring plus top-level-symbol reads, not from executing
the code — a row describes what a file declares, and behavior hidden
behind dynamic dispatch or feature flags may read differently at
runtime. `__pycache__` directories were excluded throughout. `scripts/`,
`config/`, and test trees were out of scope for this inventory; several
modules reference them (topology payload notes a move from
`scripts/ingest_github.py`), so a follow-up pass should cover those
trees before any extraction of a component into a library or service.
