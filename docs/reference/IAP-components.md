# IAP Components — System Map

Status: living reference. Update on every structural change (new package,
new router, new adapter, new workflow, new port). Verification checklist at
the end. Mapped from the code; anything here that the code contradicts is
wrong — fix this file, not the code.

## Runtime topology

Two processes, one orchestrator, shared stores. HTTP returns fast; all
investigation work runs durably in the worker.

```mermaid
flowchart LR
    subgraph PROCS["Processes (main.py launches both)"]
        API[FastAPI gateway<br/>sync HTTP]
        WORKER[Temporal worker<br/>workflows + activities]
    end
    TEMPORAL[(Temporal server<br/>durable execution)]
    PG[(PostgreSQL + RLS<br/>system of record)]
    ELASTIC[(Elastic<br/>log evidence)]
    MODELS[LLM providers<br/>Anthropic / OpenAI / Azure]
    SOURCES[Tenant systems<br/>DBs, services, repos]

    API --> TEMPORAL
    WORKER --> TEMPORAL
    API --> PG
    WORKER --> PG
    WORKER --> ELASTIC
    WORKER --> MODELS
    WORKER --> SOURCES
```

## Layer map — boundaries and interactions

```mermaid
flowchart TB
    subgraph EDGE["Edge — sync entry points"]
        API2[FastAPI app<br/>api/app.py + v1/routers]
        MCP[MCP server<br/>mcp/server + tools]
        CLI[Operator CLI<br/>cli/onboard.py]
    end

    subgraph ORCH["Orchestration — async execution"]
        WF[Temporal workflows<br/>worker/workflows]
        ACT[Temporal activities<br/>worker/activities]
    end

    subgraph APP["Application — decision making"]
        LOOP[Investigation loop<br/>investigation/reasoning.py + planner]
        INTAKE[Intake & batch<br/>intake + batch_intake]
        VERIFY[Verification & proof<br/>verification + proof]
        CONT[Continuation<br/>continuation]
        CTX[Context compiler<br/>context_compiler + memory]
        PROF[Profiles & onboarding<br/>profile + onboarding]
        KNOW[Knowledge / chat / reporting<br/>knowledge + chat + reporting]
        UNDERSTAND[[Proposed: understanding<br/>frame + vocabulary + bundle]]
    end

    subgraph PORTS["Ports — hexagonal boundary"]
        P[Port protocols<br/>ports/protocols + per-area ports]
    end

    subgraph INFRA["Infrastructure — adapters"]
        PG2[(Postgres + RLS<br/>persistence/*_repository)]
        CODE[Code evidence<br/>evidence/code + BM25]
        STATE[State evidence<br/>evidence/state]
        LOGS[Log evidence<br/>evidence/logs]
        DS[Datasource evidence<br/>evidence/datasources]
        RT[Runtime evidence<br/>evidence/runtime]
        LLM[LLM gateway<br/>reasoning/*_adapter]
        CFG[Config / secrets / telemetry]
    end

    subgraph EXT["External systems"]
        MODELS2[Anthropic / OpenAI / Azure]
        SOURCES2[Tenant systems<br/>DBs, Elastic, services]
    end

    subgraph HARN["Certification — offline"]
        HARNESS[Harness<br/>canonical + capture + freeze + ledger]
    end

    API2 --> WF
    MCP --> LOOP
    CLI --> PROF
    UNDERSTAND -.->|pre-reasoning| LOOP
    API2 -.->|intake path| UNDERSTAND

    WF --> ACT
    ACT --> LOOP
    ACT --> VERIFY
    ACT --> CONT
    LOOP --> CTX
    LOOP --> INTAKE
    CTX --> VERIFY

    LOOP -.->|depends on| P
    VERIFY -.->|depends on| P
    PROF -.->|depends on| P

    P --> PG2
    P --> CODE
    P --> STATE
    P --> LOGS
    P --> DS
    P --> RT
    P --> LLM

    CODE --> SOURCES2
    STATE --> SOURCES2
    LOGS --> SOURCES2
    DS --> SOURCES2
    RT --> SOURCES2
    LLM --> MODELS2

    HARNESS -.->|replay + certify| WF
    HARNESS -.->|replay + certify| LOOP
```

## Hard boundaries

- **Ports seam.** Application code depends only on `ports/` protocols, never
  on adapters. This is what lets new components (and their tests) depend on
  `CodeSearch` / `RunStore` / `EvidenceBank` without touching Postgres.
- **Sync/async seam.** The API gateway never runs investigation work; all of
  it flows through Temporal workflows and activities.
- **Tenant enforcement below the application.** RLS, tenant guards, and role
  checks live in Postgres and the store adapters (`persistence/rls.py`,
  `role_guard.py`, `pg_guard.py`, `api/tenant.py`), not in the loop.
- **Evidence bank as the citation gate.** Only banked rows are citable;
  orientation context must never leak into proof.

## Components

### Edge — sync entry points

| Component | Key modules | Responsibility | Talks to |
| --------- | ----------- | -------------- | -------- |
| FastAPI gateway | `api/app.py`, `api/v1/routers/` (investigations, evidence, hypotheses, profiles, onboarding, continuations, knowledge, chat, jobs, timeline, events, reference_docs, capabilities, health) | Request validation, tenant scoping, rate limiting, dispatch to Temporal; serves reads (evidence, hypotheses, timeline, reports) | Temporal workflows, Postgres repos (reads), tenant/security middleware |
| MCP server | `mcp/server.py`, `mcp/tools/` (evidence_detail, runtime_evidence, trace_investigation, reference_docs) | Tool surface for agents: evidence detail, runtime evidence, trace-by-ID | Investigation services directly (bypasses HTTP, not the loop) |
| Operator CLI | `cli/onboard.py` | Tenant and application onboarding, profile generation and persistence | Profile registry, onboarding dispatch/probe/grant stores |

### Orchestration — async execution

| Component | Key modules | Responsibility | Talks to |
| --------- | ----------- | -------------- | -------- |
| Workflows | `worker/workflows/` (run_investigation, continuation, bulk_intake, indexing, maintenance, analytics, forcing) | Durable execution graphs, retries, budgets, continuation grants | Activities, Temporal server |
| Activities | `worker/activities/` (reasoning, execution, verification, fulfillment, lifecycle, inputs, knowledge, topology, batch, continuation, analytics, common) | Unit of retriable work: one reasoning turn, one evidence fetch, one verification | Application services, ports |
| Bootstrap | `bootstrap/worker.py`, `main.py` | Process entry: FastAPI gateway plus Temporal worker launcher, layered config (`.env*` files, then YAML, then runtime env and secret chain) | Everything at startup |

### Application core — decision making

| Component | Key modules | Responsibility | Talks to |
| --------- | ----------- | -------------- | -------- |
| Investigation loop | `investigation/reasoning.py`, `planner.py`, `action_policy.py`, `claim_shape.py`, `claim_identity.py`, `memory.py` | The reasoner turn loop: plan next action, route across evidence families, enforce one-action cardinality and loop budget | Context compiler, evidence gateway, verification |
| Context compiler | `context_compiler.py`, `context.py`, `runtime_evidence.py` | Builds what the model sees each turn; runtime evidence attachment | Evidence providers, memory |
| Verification & proof | `verification.py`, `validator.py`, `proof/*`, `evidence_detail.py`, `cross_claim.py` | Claim grounding, contradiction detection, verdict statements, proof commits | Evidence store, hypothesis store |
| Intake | `intake/*`, `batch_intake` router and repository | Problem intake, batch intake, input requirements, forcing rules | Profiles (templates, grants), workflows |
| Continuation | `continuation.py` plus workflow, `continuation_repository` | Follow-up runs with grants; the mechanism referenced-run bundles ride on | Prior runs via run store |
| Profiles & onboarding | `profile/*`, `onboarding/*`, `onboarding_agent/*`, `integrations/profile_gen` | Application profiles, query templates, datasource grants, dispatch/probes/coverage/acceptance flow | Profile and onboarding repos |
| Knowledge / chat / reporting | `knowledge/*`, `chat/*`, `reporting/*`, `finding/*`, `correlation/*`, `topology/*` | Knowledge retrieval, operator chat, aggregate reports, finding clusters, correlation engine | Knowledge/evidence stores, LLM gateway |
| Proposed: understanding | `application/understanding/*` (design only, DRAFT in `../design`) | Pre-reasoning Problem Frame, profile-bound vocabulary, context bundle, strict by-ID lookup | Sits between intake and the loop; owns reference resolution for all tenants |

### Domain — the language of the system

Pure models and rules, no I/O: `domain/investigation` (run models, loop
versions, forcing rules, pivot review), `domain/evidence` (evidence models,
providers, qualification, completeness), plus `entity`, `hypothesis`,
`finding`, `proof`, `profile`, `timeline`, `topology`, `reference`,
`knowledge`, `continuation`, `events`, `provenance`, `observability`,
`common`. Loop versions, claim bindings, and version pins live here.

### Ports — the hexagonal seam

`ports/protocols.py` aggregates per-area protocols (`ports/evidence/*`,
`ports/reasoning/*`, `ports/persistence/repositories.py`,
`ports/profile/*`, `ports/security/*`, `ports/messaging/*`,
`ports/scheduling/*`, `ports/observability/*`, `ports/knowledge/*`,
`ports/reporting/*`, `ports/topology/*`, `ports/correlation/*`,
`ports/reference/*`, `ports/artifacts/*`, `ports/extension/*`,
`ports/secrets/*`). Application depends on these; infrastructure
implements them.

### Infrastructure — adapters

| Component | Key modules | Responsibility | Talks to |
| --------- | ----------- | -------------- | -------- |
| Persistence | `persistence/*_repository.py`, `models.py`, `rls.py`, `pg_guard.py`, `role_guard.py`, `quota_enforcer.py`, `retention.py`, `buffered.py` | One repository per aggregate (investigations, evidence, hypotheses, profiles, runs, jobs, chat, knowledge, timeline, onboarding dispatch/probe/grant/coverage/acceptance/registry/request/deletion, proofs, findings, contradictions, transitions); RLS enforcement, quotas, retention | PostgreSQL |
| Code evidence | `evidence/code/` (BM25 search, tokenizer, ranking, call graph) | Repository search, symbol navigation, caller enumeration over onboarded checkouts | Onboarded source trees plus index |
| State evidence | `evidence/state/` | Datasource state reads via granted templates | Tenant databases |
| Log evidence | `evidence/logs/` | Log search, exemplars, layout discovery | Elastic / tenant log stores |
| Datasource evidence | `evidence/datasources/` | Template-bound queries with declared bind parameters | Tenant systems |
| Runtime evidence | `evidence/runtime/` | Runtime-attached evidence, MCP connections | Live systems via MCP |
| LLM gateway | `reasoning/factory.py`, `openai_adapter.py`, `anthropic_adapter.py`, `streaming_adapters.py`, `json_recovery.py`, `pricing.py` | Provider selection, streaming, JSON repair, cost accounting | Anthropic / OpenAI / Azure |
| Config / secrets / security | `configuration/*`, `secrets/*`, `security/*`, `api/tenant.py`, `api/rate_limit.py` | Layered config, JWKS, secret manager chain, tenant guards | Env, secret managers, identity provider |
| Messaging / scheduling | `messaging/*`, `scheduling/*` | Events, background jobs, maintenance schedules | Temporal, PostgreSQL |
| Observability | `observability/*`, `telemetry/*` | Structured logging, metrics, agent metrics | Log pipeline, metrics backend |

### Certification — offline

`harness/` (`canonical`, `capture`, `control`, `freeze`, `ledger`,
`metrics`, `registry`, plus `harness/cli.py`) replays frozen runs
deterministically and certifies behavior — the run-level counterpart to
component-scope suites that certify against a real database.

## Integration seams for in-flight work

- The proposed understanding component lands on one seam only — intake to
  loop — and touches three existing pieces: it reads profiles (vocabulary
  home), feeds the context compiler (bundle in, one fetch instead of N
  turns), and banks through the existing evidence path. No new store, no
  new provider.
- Load-bearing trio for anything the model sees in a turn: the reasoner
  loop, the context compiler, and runtime evidence. Changes to turn content
  run through `context_compiler.py` and `runtime_evidence.py` — a bundle
  assembler needs an integration seam there, not just a pre-loop handoff.

## Keeping this file current

Update triggers: new top-level package under `application/`, `domain/`,
`infrastructure/`, or `ports/`; new router, workflow, activity, adapter, or
evidence provider; any new cross-boundary arrow.

Verification pass (five minutes):

1. List each layer directory and diff against the tables above.
2. Confirm `ports/protocols.py` still aggregates what the tables claim.
3. Confirm `api/v1/routers/` and `worker/workflows/` match the edge and
   orchestration rows.
4. If the proposed understanding component lands in code, move its row
   from proposed to current and record the integration seam used.
