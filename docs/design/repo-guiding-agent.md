# Design: RepoGuidingAgent plus gateway scope hints

First step of the source-code onboarding run. The planner's first decision — which repo to start from — moves into a standalone, independently testable routing agent. It returns ranked **repos**; the loop resolves those repos to gateway datasource scope through the inventory (repos own the repo→gateway map, the gateway never learns it). Resolution output flows into the C04 gateway as ordering-only scope hints: performance, never admissibility. Deterministic ranker plus optional LLM judge, measurable top-k.

## Context

The estate under analysis holds ~47 Java microservices (~8.4k files, ~1.9M LOC) with overlapping responsibilities: several services touch pricing, several touch checkout-adjacent flows. A planner that fans out blindly across all of them spends its turn budget before reasoning starts; a planner that guesses the starting service from model priors makes an unmeasurable judgment call at the most leveraged point in the run.

C08 frames the problem deterministically (kind, fingerprint, references) but says nothing about *where* to look. C02's planner owns scope but currently has no scoped starting point — its first move is unconstrained. C04's `EvidenceRequest` carries a hard `datasource_ids` scope (admissibility + grant discipline) but no notion of preference order, so every pull is either fully scoped by the caller or fully fanned out.

The router closes exactly this gap: frame in, ranked starting services out, hints into the gateway. This run assumes no database access, so routing signals are static inventory plus frame text only — no live catalogs, no log volumes, no grant-gated reads.

## References

- `docs/plans` run notes — source-code-only scope, measure-first mandate, hint semantics (performance only, hinted == unhinted results), Phase 0 boilerplate first.
- `src/inquest/intake/framing.py` — deterministic frame values (`frame_id`, kind, references) the router consumes; content-derived, tenant-scoped.
- `src/inquest/intake/model.py` — `ProblemFrame`, `FrameReference`, closed kind vocabulary.
- `src/inquest/evidence/model.py` — `EvidenceRequest` (`datasource_ids` hard scope), `EvidenceResult` (ranked rows, truncation flags, miss discipline), `EvidenceGatewayPort.retrieve`.
- `src/inquest/foundation/llm/` — `LlmCompletionPort` plus purpose-built drivers from `build_llm_client_for`. Consumed by the agent when wired; the deterministic path needs no model.
- `src/inquest/reasoning/model.py` — `ProviderPort` (existing C02 provider stub) and turn/planner values the step-zero wiring builds against.
- `docs/design/c08-intake-and-triage.md` — D1 one-problem-per-call; frames carry question identity, never service identity.

## Goals / Non-Goals

**Goals:**

- Standalone RepoGuidingAgent: frame in, ranked starting services out, testable alone with top-k goldens.
- Deterministic v1 ranking over closed signals (frame refs × repo inventory). No model calls on the routing path.
- Gateway `scope_hints`: ordered preference consumed for fan-out order and budget allocation; results identical with or without hints.
- Planner consumes the agent as step zero; the call and its outcome are logged and measured.
- Hint-hit rate ("fraction of evidence hits inside the hinted set") reported as a first-class benchmark metric.

**Non-Goals:**

- Google provider for tool calling — excluded until driver parity (R6).
- Capability grants and audit logging on the MCP server — not yet; calls are tenant-scoped reads only.
- Static repo inventory — v1 reads an operator-provided snapshot (content-hash versioned); a table arrives only if the snapshot needs history.
- Multi-service fan-out planning, ownership inference, dependency-graph routing — the agent ranks starting points; traversal stays with C05/C07.
- Database-backed signals (catalog volumes, log shapes, grant maps) — excluded by the source-only run scope; the signal set grows when Oracle/logs land. Landed: `docs/design/datasource-analyzer.md` specifies the analyzer-fed signals (verified owns, per-schema hot lists, freshness, grant-aware ordering) under the reorder-never-narrow law (D12); routing consumes them through the existing ranker and tool seams with no port change.
- Chat, CLI, or edge surfaces for routing questions.

The provider-wiring HTTP shortcut is a scratch-only surface. `create_app` uses
`EdgeConfig(deployment="scratch")` by default for existing local/test callers,
where `POST /v1/agent/route` remains unauthenticated. A production caller must
pass `EdgeConfig(deployment="production")`; that configuration omits the
scratch router rather than relying on middleware authentication.

**Requirements:**

- REQ-route-001: Given a framed problem and a repo inventory, the agent returns ranked candidates with reasons; the correct starting service for golden questions lands in the top-k.
- REQ-route-002: Gateway pulls with hints consult the same sources as pulls without hints. Untruncated pulls return byte-equal results; truncating pulls may differ only in which rows survive the cap, with hinted services preferred. Hints never add or remove a source.

## Decisions

### R1: Standalone agent behind its own port; planner calls it as step zero

The agent never holds the inventory — it reads it per call through a second port, so onboarding can add and remove repos through the same seam the router reads:

```python
# routing model (src/inquest/routing/model.py; plain strings, no intake import — see R7)
class RepoEntry(BaseModel):  # one inventory row, frozen
    repo_root: str  # checkout anchor (service dir or monorepo path)
    service_names: tuple[str, ...]  # services hosted here; usually one
    datasource_ids: tuple[str, ...]  # gateway scope keys for those services
    owns: tuple[str, ...] = ()  # owned nouns: tables, queues, API prefixes
    exposed_paths: tuple[str, ...] = ()  # served route templates; functionality signal
    aliases: tuple[str, ...] = ()  # deprecated, ignored by routing; reads only
    summary: str = ""  # what the repo does, max 50 words; the judge ranks on this
    responsibilities: str = ""  # what the repo owns operationally; curated
    workflows: str = ""  # key transactional flows it handles; curated


class RepoHint(BaseModel):  # one ranked repo, frozen
    repo_root: str
    rank: int  # 1-based position in this answer
    reason: str  # which signal fired, in one line


class ScopeHint(BaseModel):  # gateway-side scope, frozen; the loop builds these
    datasource_id: str
    rank: int
    reason: str


class RoutingRequest(BaseModel):  # frozen
    tenant_id: str
    frame_id: str  # the C08 frame being routed, by value only
    kind: str = ""  # investigation kind token; empty unknown
    references: tuple[RoutingReference, ...] = ()  # frame refs as plain data
    query: str = ""  # turn focus text; feeds name overlap only


class RoutingResult(BaseModel):  # frozen, ordered
    tenant_id: str
    hints: tuple[RepoHint, ...]  # rank order; may be empty (no signal)


@runtime_checkable
class RepoGuidingAgentPort(Protocol):
    """Rank starting repos. Deterministic: same frame plus inventory, same ranking."""

    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Return ranked repos with reasons. Empty hints means route blind."""
        ...

    async def resolve_scope(
        self, tenant_id: str, hints: tuple[RepoHint, ...]
    ) -> tuple[ScopeHint, ...]:
        """Resolve repo hints to gateway datasource hints, in repo rank order."""
        ...


@runtime_checkable
class RepoInventoryPort(Protocol):
    """Serve the repo inventory. Reads power routing; writes power onboarding."""

    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return the snapshot in stored order. Empty store routes blind."""
        ...

    async def add_or_update(self, entry: RepoEntry) -> None:
        """Upsert one entry keyed by repo_root. Onboarding writes through here."""
        ...

    async def remove(self, repo_root: str) -> None:
        """Delete one entry by repo_root. Unknown roots fail closed."""
        ...
```

The planner's first action is `route`, and the hints flow into the step-zero evidence pull. No heuristic lives in the planner: a standalone agent is testable without a loop, a gateway, or a model; a planner-embedded first guess would be none of those. Rejected: planner-owned heuristic routing (burns turn budget on routing mistakes, unmeasurable in isolation) and a pre-reasoning C08 step (C08 frames questions deterministically and stays judgment-free; ranking is judgment, even when deterministic).

When an `LlmCompletionPort` is wired in, `route` renders the frame plus the snapshot into a repo-shaped prompt (`render_routing_prompt`: 3-rule rubric — OWNS first, then workflow plus summary and exposed-path match, then named-service; keyword overlap is never grounding) plus the full R6 tool set (`routing/tools.py:routing_tools`, read-only graph reads plus terminal submit), calls the model with `tool_choice=required`, and requires exactly one terminal `submit_repo_ranking` call (max 3, best first). The prompt distinguishes successful empty reads from unavailable reads. The loop runs at most 5 turns and stops graph reads only on an identical canonical result digest or the hard turn cap. Text answers remain as fallback for text-only drivers. Strict parsing rejects malformed fields, duplicate roots, mixed terminal calls, oversized output, and all-unknown answers; these return `outcome=unparseable` rather than an accidental server error. The closed result outcomes are `ranked`, `no_match`, `unparseable`, `unsupported_provider`, `budget_exhausted`, and `unavailable`. The entire route has one cancellation-safe deadline, and independent live datasource reads run concurrently under a bounded semaphore. `strategy` records the engine while `outcome` records why the answer is empty or ranked. The loop resolves repo hints to `ScopeHint`s via `resolve_scope` before the step-zero pull — the gateway only ever sees datasource scope, never repos.

### R2: Deterministic ranker with corpus-derived signals, repo-first

Ranking is a pure function over the request plus the snapshot. One grounding gate plus per-field BM25, all deterministic, all auditable from the reason string:

1. **Reference hit** (gate weight 100) — a frame reference head matches an owned noun (`table:pk` grounds on the table; `investigation` UUIDs never match), or a path-kind reference (`path`, `api`, `route`, `endpoint`, `url`) matches a served route template. Comparison is case-folded and stem-insensitive (`carts` grounds `cart`).
2. **Per-field BM25** — the query scores three document fields independently with Okapi BM25 (`code_intel/bm25.py`, k1 1.2 / b 0.75) over identifier-aware tokens with natural-language stopwords removed: exposed paths (weight 0.5), service names (weight 0.3, camel and separator splits), curated text (weight 0.2, over summary plus responsibilities plus workflows). Path templates strip `{placeholders}` and `:params` before tokenizing; blank fields abstain. **Stopwords are per-field** — a token frequent in most names (e.g. `service` in a `*-service` estate) carries no name signal but can still fire as a path or curated token. Remaining matches list the token (`path:orders`, `name:checkout`, `desc:payment`). Aliases are ignored. BM25 positivity and reason overlap share one tokenization, so a scoring field always names its tokens — empty reasons are unrepresentable.
3. **Lookup boost** (weight 1) — `lookup` kinds up-rank entries that already fired a reference hit. Small, documented, never decisive alone.

Ties break on `repo_root` sort. Every hint carries the firing signals (`"ref:orders + path:orders + name:checkout"`); token lists in reasons are sorted and bounded. Hints name repos, not datasources — one hint per repo, no fan-out inside the answer. No scores leave the agent — only ranks and reasons — so callers cannot over-fit to weights a later version re-tunes. `aliases` remains on the entry for reads only and is ignored by ranking, prompt rendering, and the digest. Empty hints is a valid answer and means today’s blind behavior downstream. The inventory digest covers `repo_root`, service names, datasource ids, owns, exposed paths, summary, responsibilities, and workflows; alias edits never move it, path edits do.

### R3: Hints are database-hint-like — performance only

`EvidenceRequest` gains one field; nothing else changes shape:

```python
scope_hints: tuple[ScopeHint, ...] = Field(
    default=(), description="Preference order for fan-out. Never admissibility."
)
```

Gateway behavior with hints present: consult hinted services first within the existing family order (hints reorder *services*, never families); expand to remaining granted scope on miss while budget lasts; skip hinted-but-ungranted services with the existing `ungranted:<reason>` miss. The `datasource_ids` hard scope keeps its exact semantics — hints and hard scope compose (hints order within scope). `ScopeHint.datasource_id` reuses the `EvidenceRow.datasource_id` vocabulary ("owning datasource or repo scope"), so no new identity scheme is introduced.

### R4: Hints reorder; they never narrow, and the gateway already consults everything

The gateway fans out to all configured sources every pull — hints only change consult order within multi-source families (catalog today; row stays single-source by design, code/table/log are single-scope until the estate-scale slice). No expansion machinery is needed because nothing is ever skipped: the consulted set with hints equals the set without. Truncation survival is the lever: hint-ordered rows survive caps preferentially, which is exactly the performance effect. A wrong hint therefore costs consult order, never coverage — the answer is still found, at worst in the same position as an unhinted pull. The alternative (escalate to the planner for re-route) was rejected for the same reason it always was: no round trip is needed when nothing was skipped.

### R5: Static inventory input, content-hash versioned, no migration

v1 takes the repo inventory as a frozen input value (operator-provided snapshot of `RepoEntry` rows). The snapshot's content hash is logged at build/first-use and asserted in goldens, so a stale inventory is measured drift, not silent rot. No table, no migration, no RLS surface: inventory is configuration shaped like data, and it stays that way until something needs its history — at which point that need gets its own design note.

### R6: Agentic judge with repo-graph tools; deterministic ranker is the floor

The agent asks the model for up to three starting repos over the full snapshot (no shortlist — fifteen repos fit comfortably) and validates every id against the snapshot before returning. When wired, the model may call repo-graph tools before answering; the terminal call is always `submit_repo_ranking`. Tool results are local reads over cached `RepositoryDetails` plus `RouteMap` artifacts — never new extraction. Live source status is explicit (`available_with_data`, `available_empty`, `unavailable`, `not_configured`, or `fallback-stale`) and is rendered distinctly. Signals, snapshot, and evidence reads retain independent status entries; a non-empty snapshot used after an evidence read fails is marked `fallback-stale` with bounded snapshot provenance and age in the prompt and graph-tool result. When no LLM is wired, the deterministic ranker decides; an unsupported provider, malformed answer, unavailable read, or exhausted budget stays visible in the outcome rather than being relabeled as no-match. The deterministic core remains the benchmark baseline and no-LLM path.

Full tool set (all pure, tenant-scoped, bounded; capped lists carry explicit `truncated`/`total` flags, never silent cuts):

- `repos.list` — snapshot rows (`repo_root`, services, owns; no curated text, no aliases), capped.
- `repos.get` — one entry projection with curated `summary` plus `responsibilities`, `workflows`, and paths; unknown root returns a tool error.
- `owns.lookup` — repos owning a noun, same stemming as R2; requires the noun, capped.
- `services.list` — `RouteNode` rows optionally filtered by repo, with controllers, exposed paths, labels, identity grade; capped.
- `routes.by_path` — edges whose operations contain a path, plus owning servers; requires the path, capped.
- `routes.neighbors` — inbound/outbound `RouteEdge` peers for a service key, with grade filter; requires the service, capped.
- `edges.unresolved` — `UNRESOLVED` connections grouped by logical target and reason; capped.
- `tables.for_repo` / `tables.hubs` — owned nouns plus fan-in fan-out; per-repo reads require the root, capped.
- `datasources.signals` — verified plus hot for one datasource with firing reasons; requires the id; unknown ids read unsigned.
- `datasources.hot` — hot datasources with reasons; capped.
- `tables.hot` — hottest tables for one datasource with reasons; requires the id, optional schema filter, capped.
- `submit_repo_ranking` — terminal tool, `{hints: [{repo_root, reason}]}` max 3, validated like text answers.

Turn budget: 3 turns is the success target; 5 is the hard max. Stop early only when the canonical digest of a complete tool-result batch repeats. Expired budget returns `budget_exhausted`. The end-to-end route deadline cancels live reads and provider calls and leaves no unbounded routing task behind.

Provider exclusion: Google is excluded until its driver gains send plus parse parity with the OpenAI-compatible and Anthropic drivers. Routing with `provider=google` plus tools fails closed at request build.

### R7: Planner wiring is a call, not a claim

Step zero calls `route`, resolves repo hints to gateway scope via `resolve_scope`, records the resolved hints on the turn, and passes them into evidence pulls as `scope_hints`. The planner never edits, reweights, or second-guesses hints — if hints are bad, the benchmark's hint-hit rate says so and R6 triggers. The turn's `TurnResult` carries the consumed guidance (`scope_hints` plus `repo_hints` plus `routing_strategy`, empty when unrouted) so callers read it from the return value, not the table; the routing request and the routing answer are both DEBUG-logged at the call site (request by frame/kind/counts, never raw query text; answer carries repo count plus resolved datasource ids), and the terminal turn landmark carries `strategy` plus hint count. Planner judgment starts at step one, over evidence, not over routing.

### R8: Routing decisions persist in their own table, one row per engine

Each routed turn writes one `routing_decision` row per engine that ran, keyed `(tenant_id, investigation_id, turn_index, strategy)` (`RoutingDecisionStorePort`, `DbRoutingDecisionStore`, migration `0008`). Rows store the engine's repo hints and closed `outcome` (not resolved scope — resolution is deterministic from the digest-pinned snapshot). Migration `0022_routing_outcome` backfills existing rows as `no_match`. Agentic mode writes the LLM row (engine of record) plus the deterministic control row over the same frame and inventory digest; deterministic mode writes one row; no router means no rows. Writes are best-effort — failure logs `routing decision unwritten` with traceback and the turn continues blind, because routing must never gate the investigation. A missing row means unwritten, and replaying the same engine key returns the recorded hints and outcome unchanged.

### R9: Repo-graph tools ship in-process and over MCP

The tool implementations in R6 are plain functions over cached registry plus route-map artifacts, called directly by `RepoGuidingAgent.route`. The same nine reads are also served externally by `routing/mcp_server.py`: stdio for spawned use and SSE (`GET /sse` plus `POST /messages`) for networked use, both speaking JSON-RPC with the protocol version the handshake announces. Every tool takes a required `tenant_id` that scopes inventory, route-map, and detail reads; `submit_repo_ranking` is judge-terminal and never exposed. No capability grants or audit logging yet — a later task owns that surface.

### R10: Curated text stays curated; services and edges never rewrite it

`onboard_repository` takes `summary` (max 50 whitespace-split words, fail closed), `responsibilities`, and `workflows` as operator-curated text. Services, connections, owns, and exposed paths arrive as separate fields and are stored separately; nothing mined is merged into the curated text. The router consumes them as independent signals (R2): curated tokens reinforce, owns ground references, names match services, paths match functionality. Aliases are accepted on reads but ignored everywhere else. This keeps curation auditable and the digest meaningful — curated-text edits move the digest, mined-graph changes move the route map, never both at once. The prompt renders at most 100 tokens per repo (chars/4; truncation order workflows, responsibilities, paths) and the whole prompt stays under 100 tokens times repos plus two.

## Data Storage

The inventory snapshot stays operator material (like the estate checkouts): versioned by content hash, referenced by value, never committed. The agent never holds it — it reads per call through `RepoInventoryPort`, today backed by a file store (`StaticRepoInventory` over the corpus file, read-modify-write under the blocking bridge). Turn rows still carry no hints — routing decisions live in their own `routing_decision` table (`RoutingDecision` row: hints, model, inventory digest, strategy), one row per engine per turn, so the engine of record and the deterministic control sit side by side for later hint-hit attribution. The benchmark's hint-hit attribution derives from the retrieval ledger's per-service accounting, which Phase 3 establishes.

## Data Structures

Input and output schemas stay separate, never shared. `RoutingRequest` references the C08 frame by value (`frame_id`, kind, references) — never by row, never by live read. `RepoEntry` is inventory, not state: frozen, operator-supplied, hash-versioned, carrying the repo→gateway map (`datasource_ids`) so fan-out needs no glue lookup. `ScopeHint` is defined once and shared by value between the agent answer and the gateway request field (same frozen shape, no translation layer to drift). `RoutingResult.hints` may be empty; empty is today's behavior downstream, not an error.

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `RepoGuidingAgentPort` | `route(request) -> RoutingResult` + `resolve_scope(tenant, hints) -> ScopeHint...` | New; deterministic ranker plus agentic judge with repo-graph tools; scripted fake for planner tests |
| `RepoInventoryPort` | `list/add/remove` | New; file-backed v1, onboarding writes through the same seam later |
| `EvidenceGatewayPort` | `retrieve(request) -> EvidenceResult` | Unchanged shape plus optional `scope_hints`; `datasource_ids` semantics untouched |
| `LlmCompletionPort` | `complete(request) -> CompletionResult` | Tools plus `tool_choice` supported on OpenAI-compatible and Anthropic drivers; Google excluded until parity; routing uses `tool_choice=required`, temperature 0 default |

Builders land with services: `build_repo_guiding_agent(inventory, llm=None)` returns the deterministic ranker, or the LLM judge when a purpose-built client is passed in; planner wiring is a call-site change (optional router on the loop and builder, hints into the step-zero pull), no new builder. No routes, no CLI, no new outbound clients.

### LLM configuration

Dotted names are canonical; env vars replace `.` with `_` and uppercase (`inquest.llm.routing.model` reads `INQUEST_LLM_ROUTING_MODEL`). Mirrors the estate convention (`restclient.def.<client>.endpoint`): one flat variable per leaf, secrets via `SecretStr`, never logged.

| Dotted name | Env var | Default |
|---|---|---|
| `inquest.llm.default-provider` | `INQUEST_LLM_DEFAULT_PROVIDER` | `openai` |
| `inquest.llm.default-model` | `INQUEST_LLM_DEFAULT_MODEL` | `""` (fail-closed) |
| `inquest.llm.default-timeout-s` | `INQUEST_LLM_DEFAULT_TIMEOUT_S` | `60.0` |
| `inquest.llm.default-max-tokens` | `INQUEST_LLM_DEFAULT_MAX_TOKENS` | `1024` |
| `inquest.llm.default-api-key` | `INQUEST_LLM_DEFAULT_API_KEY` | Required for Azure; fail-closed naming purpose and provider |
| `inquest.llm.default-end-point` | `INQUEST_LLM_DEFAULT_END_POINT` | Required for Azure (note the `END_POINT` spelling); trailing `/` stripped |
| `inquest.llm.default-deployment` | `INQUEST_LLM_DEFAULT_DEPLOYMENT` | Required for Azure; rides the URL path and the `model` body field |
| `inquest.llm.default-api-version` | `INQUEST_LLM_DEFAULT_API_VERSION` | `2024-02-01`; pinned per resource |
| `inquest.llm.routing.provider` | `INQUEST_LLM_ROUTING_PROVIDER` | Falls back to default |
| `inquest.llm.routing.model` | `INQUEST_LLM_ROUTING_MODEL` | Falls back to default |
| `inquest.llm.routing.temperature` | `INQUEST_LLM_ROUTING_TEMPERATURE` | `0.0` |
| `inquest.llm.routing.max-tokens` | `INQUEST_LLM_ROUTING_MAX_TOKENS` | Falls back to default |
| `inquest.llm.<provider>.messaging.endpoint` | `INQUEST_LLM_<PROVIDER>_MESSAGING_ENDPOINT` | Provider default URL |
| `inquest.llm.<provider>.messaging.api-key` | `INQUEST_LLM_<PROVIDER>_MESSAGING_API_KEY` | Required; fail-closed naming purpose and provider |
| `inquest.llm.<provider>.messaging.api-version` | `INQUEST_LLM_<PROVIDER>_MESSAGING_API_VERSION` | Driver default (header or path per provider) |
| `inquest.llm.<provider>.messaging.timeout-s` | `INQUEST_LLM_<PROVIDER>_MESSAGING_TIMEOUT_S` | Falls back to `default-timeout-s` |

`build_llm_client_for(config, "routing")` resolves provider, model, connection, sampling, and timeout into one bound instance; unknown purposes and missing models or keys fail closed by name. The `azure` provider posts the OpenAI chat shape to `{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=...` with the `api-key` header — same envelope as the reference SDK client, raw `httpx` underneath. Its connection (key, end-point, deployment, api-version) lives at the default level, one Azure resource per topology; sampling still varies per purpose. Temperature 0.0 keeps ranking judgments as stable as the provider allows — no seed pinning, since identical answers are not required, only identical contracts.

## Implementation Detail

Assembly order: routing values (`RepoEntry`, `ScopeHint`, `RoutingRequest`, `RoutingResult`, agent port plus inventory port) → deterministic ranker plus unit tests → file-backed inventory store with add/remove round-trip → scripted fakes plus both port contracts → planner step-zero call passing hints to the step-zero pull → gateway `scope_hints` field with hint-ordered catalog fan-out → goldens (top-k, hinted==unhinted, hinted-service survival under truncation) → benchmark hookup (hint-hit rate).

```mermaid
graph TD
    F[C08 frame: kind + refs] --> R[RepoGuidingAgent.route]
    I[Static inventory snapshot] --> R
    L[(LLM purpose client)] -.->|wired| R
    R --> H[Ranked ScopeHints + reasons]
    H --> P[Planner step zero: record hints]
    P --> G[C04 retrieve with scope_hints]
    G -->|hit in hints| E[Evidence, hint-hit logged]
    G --> E[Evidence, hint-hit logged]
    G --> B[Ledger: per-service accounting]
    B --> M[Benchmark: hint-hit rate]
```

`route` carries `@traced("routing.route")` plus `@timed("routing.route")`, one `logger.debug` at entry (tenant, frame, inventory hash, reference count) and one `logger.info` landmark at exit (tenant, frame, hint count, top hint, firing signals). Gateway fan-out logs hint-ordered consult order at DEBUG and carries the existing INFO landmark unchanged, plus per-service ledger rows that make hint-hit attribution a query, not a log scrape. Every `except` carries the traceback per the house rule. No payloads, no problem text, no inventory contents in messages — counts, ids, and hashes only. `tests/foundation/test_port_logging.py` gains the routing boundary: one DEBUG plus one terminal INFO asserted.

## Migrations

`0008_routing_decision`: one table, one composite key. `routing_decision` keyed `(tenant_id, investigation_id, turn_index, strategy)` with the shared RLS predicate; `hints JSONB`, `model TEXT`, `inventory_digest TEXT`. If the inventory ever needs history, that design note justifies its own migration.

## Testing Philosophy

### Top-k goldens

Synthetic inventories (5–12 fake services with overlapping nouns: two pricing-ish services, checkout adjacent to cart) plus questions with known starting services. Assert the correct service lands in the top-k (k pinned per golden, usually 3) and every hint carries a firing reason. Adversarial cases: same table name in two services (both hinted, disambiguation reason recorded), no signal at all (empty hints, blind behavior preserved), kind prior with and without investigation refs.

### Hinted == unhinted

Same evidence need, both paths, byte-equal `EvidenceResult` entries when nothing truncates. Truncating pulls pin the weaker guarantee: hinted-service rows survive preferentially, so the suite asserts the known answer stays on the hinted page. These suites together prove R3+R4: hints buy performance, never correctness.

### Replay and isolation

Same frame plus same inventory hash replays byte-equal rankings. Tenant-scoped inventory slices never merge: identical service names under two tenants rank within their own inventory only.

### Contract and benchmark hookup

`assert_repo_guiding_port_contract` with a scripted fake (canned ranking) and a record-replay fake (deterministic ranker over fixture inventories). The estate benchmark consumes the agent directly for hint-hit rate and consumes both gateway paths for the equality suites.

### Decision persistence

`tests/routing/test_routing_persistence.py` pins the store contract: both engines round-trip with hints intact, same-engine replay returns the recorded hints, listing is turn-major/engine-minor and tenant-scoped. The loop tests pin the wiring: an agentic turn writes the LLM row plus the deterministic control row with a shared digest, hints flow from the engine of record, and a failing store degrades to unwritten without halting the turn. Port logging asserts the `routing decision recorded` DEBUG and the `routing decision unwritten` warning.

## Documentation Plan

### `docs/design/repo-guiding-agent.md`

This document. The agent contract, the gateway seam, and the measurement story live here and nowhere else.

### Forward pointers (no rewrites)

- C02 turn-loop note: planner step-zero call when that slice lands (no turn-row change).
- C04 gateway work: `scope_hints` field, hint-ordered fan-out, and the equality suites when the gateway slice lands.
- `docs/plans/recommendations.md`: design `PLANNED` now, `IMPLEMENTED` with gate counts at build.
- Analyzer-fed signals: `docs/design/datasource-analyzer.md` (D12, Interfaces) specifies verified owns, hotness, freshness, and grant-aware ordering consumed through the existing ranker and tool seams; routing measurement gains the activity-hint-hit counterpart.

### `docs/architecture/component-build-map.md` changes

None. The router is pre-reasoning orchestration over existing seams (C08 frames in, C04 pulls out); it adds no component edge. If the LLM rerank lands, it consumes the Phase 0 port — still no map change.

## Measurement

### Historical baseline — 100-question set over a 15-repo inventory (pre-R6, archived)

Repo-first cutover, inventory digest `4ccff59c346035f8` (descriptions included). Not comparable with later runs: different question set, different inventory shape, no tools, description-based prompt.

- Deterministic ranker: **21/100** top-k. Accurate 8/20, fuzzy 3/70, fake 10/10 (empty answers where ungrounded, including both referenced fakes).
- LLM judge (temperature 0, approved repo prompt): **17/100**. Accurate 5/20, fuzzy 2/70, fake 10/10. Zero `routing dropped unknown` warnings across 100 calls — the judge stayed inside the inventory vocabulary. Typical route_ms 300–1200.
- Description signal: the only verdict change versus the no-description baseline (22/100) is one lexically ambiguous question (two repos own the two queried nouns). Before, the expected repo won a 10-point tie on `repo_root` sort luck; description reinforcement on competing repos moves it to rank 5. Recorded as ambiguity, not tuned around. No other question flips either way; the description signal adds recall (more repos fire) with no further verdict movement.

### Current — R6 tool loop (operator op-2 set, 60 questions, 11-repo inventory)

- Deterministic ranker: **46/60**. LLM judge (gpt-4.1 via Azure, full tool set): **56/60**. Combined verdicts 102/120.
- First multi-turn tool use observed live (owns.lookup chains, parallel repos.get calls); the Azure wire-shape fix for tool history was forced by this run.

## Risks / Trade-offs

### Name overlap makes top-1 a lie

Several analyzed services share noun space (two pricing-ish services, checkout-adjacent carts). Mitigation: the contract promises top-k, never top-1, and reasons make every ranking auditable. A golden pins the ambiguous cases so drift shows up as test failure, not production mystery.

### Inventory staleness is silent by default

A static snapshot rots as services rename and merge. Mitigation: content-hash version logged on every route call and asserted in goldens; the benchmark re-hashes the snapshot per run and fails loudly on unexpected change. History (and therefore a table) waits until staleness actually bites.

### Expansion can still burn budget on adversarial misses

A fully wrong hint plus a hard question spends consult order, never coverage: the consulted set is identical either way, so the worst case equals today's cost, never exceeds it. The hint-hit rate tells us whether R6 is worth building.

### Deterministic signals plateau

Closed signals may top out below the top-k bar on real questions. Mitigation: that outcome is designed in — the benchmark measures it, R6 names the response, and the port shape means the upgrade swaps an implementation, not the contract.
