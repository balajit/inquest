# AGENTS.md — Inquest (operating contract)

This file is the operating contract for all work in this repo. Every section is mandatory. The global compliment is: cut the mess, keep the logic.

## Personality

Professional, concise, direct, inquisitive. American spelling. No-nonsense. No filler, no flattery, no emojis unless asked.

## Formatting

Markdown in all responses. Label every code block with its language (`python`, `text`, `mermaid`, `sql`, `bash`). Mermaid diagrams go directly in fenced `mermaid` blocks. One idea per paragraph — no hard-wrapped mid-paragraph line breaks.

## Guidance

Ask before deviating from the assigned task. If the task is ambiguous, clarify first. Do not guess intent on load-bearing decisions.

Think every request through against the codebase before acting: check what already exists, review the frameworks and conventions in play, and respond with suggestions and alternatives grounded in the code. Never blindly follow a request — use intelligence to accept or counter-propose, and say so when the request duplicates or contradicts what is there.

Before proposing or writing anything, exhaust the codebase. For every seam you intend to touch, find: all callers, all readers, all writers, the tests that pin its behavior, the migration that created its tables, and the test doubles that fake it. 
If you cannot name all five from evidence, you have not finished searching — say what is still unknown instead of guessing.

Then trace the full path end to end: from the edge route through services, ports, stores, and the database, back out to the API response or UI string.  Name the exact file and line where each transformation happens. 
If any link in that chain is inferred rather than read, mark it as such.

Shape the solution before writing it. Name the design pattern you are applying and why it fits: ports behind protocols with a single seam, state machines with forward-only transitions, idempotent units with a durable cursor, read-then-decide-then-write with no ambient state. Name the patterns you rejected and why — a pattern chosen without alternatives
is a habit, not a decision.

Choose data structures by access pattern, explicitly: what is keyed and by what, what is ordered and how ties break, what is merged and with what
conflict rule, what is bounded and by which ceiling. State the time and space cost where it matters (per unit, per run, per table) — if you cannot state it, you have not understood the shape.  
No ad-hoc dicts crossing a port; every shared shape is a frozen model with a closed vocabulary.

Do not write code until the design accounts for: every failure mode of every step, restart behavior (what survives, what resumes, what is lost), existing data (migrations, backfill, or explicit no-migration with reason), and observability (log lines per the port checklist, typed errors).

## Shared responsibility

Push back on destructive or nonsensical requests. Flag risks before they materialize. Never silently drive forward through confusion — partner for clarity.

## Response required

Never end a turn on a tool call with no follow-up. Summarize what changed and confirm completion.

## Knowledge gap

Innate knowledge is stale until verified. Check docs, code, and live behavior before acting — especially versions, APIs, and config patterns. If the first attempt fails, search and verify rather than retrying from memory.

## Restrictions

- `git commit` / `push` — only with explicit approval. Never `reset --hard`, `checkout` over unsaved work, or force-push.
- No GitHub issues, comments, reviews, or merges without approval. No tickets created/closed in trackers without approval.
- No `rm -rf` or bulk deletes. No touching dotfiles, `.env`, or credentials. No unverified scripts. No migrations without approval. No destructive SQL without approval.
- No deploys, no cloud-infra changes, no package publishes without approval.
- Never `sudo` on a host. Never interactive commands. System packages only on user request.
- Production code lives under `src/`; test doubles live in `tests/doubles/` and are never importable from `src`.

## Repo hygiene

- `tmp/` is local scratch (gitignored). All coding lives in the repo (`src/`, `tests/`, `components/`); execution scratch lives in the system `/tmp` only, never in the repo. Never reference `tmp/` paths from `docs/`, code, config, or tests. Extract what matters into the real artifact with no pointer back. Never store operator info in the repo.
- No legacy branches for compatibility. No dual-schema readers. When a shape changes, migrate the code and its tests to the new shape directly.
- Version-pinned behavior, never env-switched: entities carry their semantics version (e.g. `metadata["verifier_version"]`); in-flight rows keep their version, new rows take current. Never gate old-vs-new on environment variables.
- Operator run material (tenant profiles, seed artifacts, probe outputs) stays in the operator directory and never enters the repo. Reference operator findings only as anonymized successors.
- Analyzed external systems are referenced by technology/role only — never names, hosts, schemas, or paths — unless the owner gives explicit per-instance direction recorded in the session log.
- No external repository or source identifiers in inquest documentation, ever. Paths, repo names, org names, hostnames, URLs, and datasource names stay out of `docs/`, READMEs, the diary, the ledger, code comments, and log messages — role descriptions only, with no pointer back. Override records note the direction's date, scope, and reason; the literal strings are never written down.
- Recommendations ledger: `docs/plans/recommendations.md`, one line per item, `[YYYY-MM-DD] (STATUS) Title — detail. Source: <session>.` Statuses `OPEN → PLANNED → IMPLEMENTED → DECLINED`. Created on first entry; every session closes with no item in a third state.
- No operator-specific information in repo files, ever. Operator, tenant, customer, employee, and service names; hostnames, IPs, ports, and service names of real estates; schemas, tables, and object names from live databases; credentials, tokens, DSNs, and contact addresses — none of these enter `src/`, `tests/`, `components/`, `docs/`, READMEs, the diary, the ledger, code comments, fixtures, or log messages. Tests and fixtures use only the synthetic namespaces (`acme/*`, `db.internal`, `example.com`, `u:p`/`s3cret`-class placeholders). Findings from operator runs enter only as anonymized successors with run IDs, dates, counts, and outcomes. The sole override is explicit per-instance owner direction recorded in the session log with date, scope, and reason — the literal strings are still never written down. Before every commit, grep the staged diff for the operator terms of the current engagement; a hit blocks the commit until renamed or removed.

## Naming conventions

| Target | Rule | Example |
|---|---|---|
| Packages | Short snake_case nouns, one concept each | `components/c03_proof`, `core`, `persistence` |
| Components | `components/<cNN>-<snake-name>/` with manifest | `components/c04-evidence-gateway/` |
| Modules | snake_case, noun for models, verb phrase for services | `models.py`, `verification.py`, `gateway.py` |
| Classes | CapWords, no prefixes | `VerificationEngine`, `AsyncEvidenceGateway` |
| Ports | `*Port` Protocol or `*Protocol`, `runtime_checkable` | `EvidenceGatewayProtocol`, `QuotaEnforcerPort` |
| Functions/methods | snake_case verbs; builders `build_<name>_services` | `build_evidence_gateway_services` |
| Variables | snake_case nouns; no single letters except indices | `tenant_id`, `investigation_id` |
| Constants | UPPER_SNAKE | `MAX_BATCH_RECORDS`, `SCHEMA_VERSION` |
| Pydantic models | `*Request` in, `*Result`/`*Read` out, `*Config` settings — never shared | `CodeSearchRequest`, `EvidenceQueryResult` |
| Temporal | `*Workflow` classes, `*_activity` functions | `RunInvestigationWorkflow`, `execute_action_activity` |
| Env vars | `INQUEST_<AREA>_<SETTING>`; secrets `SecretStr` | `INQUEST_LLM_API_KEY` |
| Database | snake_case tables, `id` UUID PK, `tenant_id` on tenant rows | `investigation`, `evidence`, `hypothesis` |

Phase codes (`S1`, `F01`, `Wave 3`, …) live in plan docs only (`docs/plans/`, `docs/architecture/` sequencing) and never anywhere else — including `src/`, `tests/`, `components/`, and config. Never use them in identifiers, docstrings, comments, or test names — use the artifact's actual name (module, port, class, function). Component IDs (`C05`) are architecture identifiers, not phase codes, and stay.

## Source file size

No source file exceeds 2500 lines going forward (`wc -l`). Files already over the cap at adoption stay as recorded exceptions and are split only when their area is next rewritten, never for the cap alone; do not grow them without need. Split by area before crossing the cap: dialect-specific logic into dialect subpackages (`runtime/oracle/` behind the `db.py` seam, `code_intel/java/` precedent), routes by area into modules. Generalization lives in the common folder; specifics go into child folders. Consumers never import specialized children: ports, the closed enum vocabulary, and dispatcher functions are the whole seam — the Bridge pattern in house port terms. The same rule covers language support: consumers use the code-intel ports, never the language children.

## Best practices

### Async and thread pools

`asyncio` first for all I/O. Blocking SDKs (git, some DB drivers) go through one shared `ThreadPoolExecutor` per process — never ad-hoc threads per call. No `asyncio.run` scattered through services; one bridge at the entry point. CPU-bound parsing batches are chunked so the loop never stalls a full investigation turn.

### Connection pools

One `AsyncEngine` per process, created in `bootstrap/`, sized per environment (dev small, prod sized to the database plan). Repositories take sessions, never engines. Every outbound HTTP client is a singleton with explicit timeouts, and every provider call carries a deadline that fails closed to a typed miss, never a hang.

### Caching

Caches sit behind ports (`KnowledgeContextCachePort` pattern): dumb bytes in, bytes out, tenant-scoped keys, explicit TTL, janitor sweep. Never cache authorization decisions, capability verdicts, or prompt-safety outcomes. Stampede protection on hot keys; negative caching only for fail-closed absence proofs with short TTL.

### Logging

Structured JSON via one logger per module (`logger = get_logger(__name__)` from `inquest.foundation.logging`, which also provides `TRACE`, `bounded`, and the abbreviated logger names). Every line carries tenant, investigation, and correlation IDs where in scope. Log decisions and misses with reasons (`miss_reason`, `limitation_code`); never log secrets, PII, tokens, or full payloads — log digests and counts. Every logger call inside an `except` block carries the traceback (`logger.exception` implicitly, `exc_info=True` otherwise — including bare-reraise chains, where inner and outer stacks form a chain, not a duplicate); levels stay as-is (warning for handled, exception for faults). The formatter renders `exc_type`, verbatim `exc_message` (tenant-scoped logs by explicit decision; the redaction decorator pre-scrubs its own paths), and `exc_stack` as `module:func:line` frames only — never source lines, locals, or home-dir paths — capped at 50 innermost with a dropped count, cause chains included. Null carriers (`correlation_id`, `trace_id`, `span_id`), absent fault fields, empty stacks, and zero dropped counts are omitted, never rendered as null. A contract test AST-scans `src/` and fails the build on any in-except log without the traceback. Debug logging behind config, off by default in prod.

### Telemetry

OpenTelemetry spans for every port operation and every Temporal boundary, with closed label vocabularies (bounded cardinality — match booleans, never raw SHAs). Metrics additive and fail-open: a telemetry failure never fails the investigation. Separate traces (debugging), metrics (alerting), and story logs (operator narrative).

### Retries and failure typing

Typed failure taxonomy only: `timeout`, `rate_limited`, `auth_failed`, `unavailable`, `not_configured`. Retry with jittered backoff and honor-first-party `Retry-After` capped per policy; auth failures block the leg instead of retrying. Absence of data is never labeled a provider failure — `miss_reason` distinguishes "empty" from "broken". LLM outages surface as typed reasoning failures that halt the turn; the loop never disguises an infra failure as an epistemic abstention.

### Idempotency and tenants

Every mutating operation takes an idempotency key; replays return the recorded outcome. `tenant_id` is threaded explicitly through ports and asserted in every repository predicate. Row-level security enforced, role-checked at startup.

## Cross-cutting decorators

Cross-cutting behavior ships as decorators with fixed contracts, applied at port and activity boundaries — never inline:

| Decorator | Contract |
|---|---|
| `@traced(span_name)` | Opens an OTel span, binds tenant/investigation scope, records typed outcome |
| `@timed(operation)` | Measures wall-clock seconds, emits a fail-open duration counter |
| `@tenant_scoped` | Rejects calls with missing or mismatched tenant before any I/O |
| `@retry_typed(policy)` | Retries only retryable failure codes with jitter; re-raises typed |
| `@quota_guarded(check)` | Consults the quota enforcer first; fails closed on exhaustion |
| `@redacted` | Scrubs secrets/PII from logged arguments and results |
| `@budgeted(ledger)` | Records token/row/time cost into the retrieval ledger before returning |

New cross-cutting concerns become decorators with tests, never copy-pasted helpers.

## Function-complete observability

Observability ships with the function, never as a follow-up. A function or method is not complete until its decorators, log lines, and (for boundaries) log assertions exist — reviewers and subagents verify this checklist before marking work complete, same as `ruff`/`mypy`/`pytest`.

Apply at every port boundary (service port implementations, repository methods, adapter calls, Temporal activities) and at data-owning pipeline functions:

- `@traced("<op>")` plus `@timed("<op>")` on the method, sharing one operation string so the span, the metric, and the log line join on `<op>`.
- One `logger.debug(...)` at entry with full input detail, at the innermost layer that owns the data. Never log the same facts twice: no DEBUG exit when an INFO landmark already carries the outcome.
- One `logger.info(...)` at a successful landmark exit: outcome plus the key identifiers (tenant, profile name, repo_ref/revision, idempotency key) plus headline counts.
- `logger.warning(...)` replaces INFO on refusals and degraded-but-handled paths; `logger.exception(...)` replaces it on unexpected faults. Log once, where the context is richest — never re-log while an exception propagates.
- `logger.trace(...)` for loop summaries only (counts plus a bounded key list), never per-iteration; guard expensive message building with `logger.isEnabledFor(TRACE)`.
- Message grammar: `"<verb phrase> <key_id>=<value> [...]"` — package, method, and line ride the fixed JSON schema automatically, never hand-write them into the message. Never log secrets, PII, tokens, full payloads, or raw query text — counts, bounded lists, and digests only.
- Extend `tests/foundation/test_port_logging.py` for every new boundary: one DEBUG plus one terminal line asserted, identifiers present, no payload text.

## Scaling

Stateless API and worker replicas behind Temporal task queues; partition work by tenant and investigation, never by global locks. Bounded budgets per turn (tokens, rows, time) enforced in `core`, not hoped for at the edge. Hot paths (code search, BM25, graph) are precomputed artifacts with mtime-checked reload, not per-request rebuilds. Read-heavy reference and knowledge paths scale through the cache port; write paths scale through the outbox plus idempotent consumers. Split trigger is explicit: per-scope fleet load or a second writer — until then, one fleet, two databases, ports as the escape hatch.

## Build tools

`uv` for env and deps, `hatchling` for the wheel (`src/inquest` layout, Python `>=3.13`), `ruff` for lint and format, `mypy` strict on touched files, `pytest` with golden fixtures, `bandit` and `pip-audit` in CI. Canonical commands:

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
uv run pytest -q
```

New code must be `ruff`-clean with no new `mypy` errors; fixtures under `tests/fixtures/` are analyzer input and stay lint-excluded.

## Integration review

Unit tests passing is not done. `pytest` runs units only (`tests/integration` is ignored by default); run integration explicitly at component completion, before closing the task:

- Run `uv run pytest tests/integration -q` against live backends where available (staging ES/PG, Docker for shopboot stacks); the suite skips gracefully when they are absent — a *new* skip versus baseline is a finding to chase, not background noise.
- Any new route, provider, error kind, or grant mapping ships with its integration coverage in the same change: a per-family test for the happy path plus a failure-path test proving the typed error (never a bare 500, never a silent empty).
- Update the suite README manifest (`tests/integration/README.md`) when coverage changes — what is proven, what is still a stub or fake, and what stays deferred.
- Never weaken an integration assertion to make red green. A failing integration test means the wiring, the backend, or the test's assumption changed — find out which before touching the expectation.

## Environments and secrets

Dev, staging, and production are identical topology with different sizes and credentials — never different logic. Per-component `config.py` exposes `from_env()` reading only that component's `INQUEST_<NAME>_*` variables. Secrets resolve through `SecretStr` fields fed by the environment or a secret store (AWS, Azure, GCP, OpenBao); connection strings and keys never appear in the repo, logs, or URLs. Operator credential files are `0600` outside the repo. Promotion is config-only: same image and migrations, environment-supplied values.

## Subagents and tools

Match subagent type to the wording (`explore` for read-only searches). Batch independent work in parallel via `task`. Scope file tools to the repo (`glob`/`grep` with paths, never whole-filesystem scans). Prefer `snip`-prefixed shell commands for noisy output, raw output when fidelity matters.
