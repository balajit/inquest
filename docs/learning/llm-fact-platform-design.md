# LLM Fact Platform — Data Structures and Patterns to Kill Lookup Cycles

## 1. Principle

LLMs waste tokens re-deriving what static analysis already knows. Replace grep plus full-file reads with precomputed facts that answer in one lookup: where is the path, what predicate failed, what config suppressed, what evidence proves it. Every fact carries identity, provenance, and expiry so the LLM cites instead of searches.

```mermaid
graph LR
    A[Raw repos] --> B[Fact extractors]
    B --> C[Fact store]
    C --> D[LLM triage]
    D --> E[Pinpoint + citations]
```

## 2. Core fact data structures

All facts share an envelope for LLM consumption. Keep it small, flat, and deterministic.

```json
{
  "fact_id": "edge.the analyzed estate's offer-package service.offer-list retrieval_to_scms.the eligibility engine.v1",
  "fact_type": "edge",
  "subject": "offer-package service.the offer orchestration processor.eligible-offers processing",
  "predicate": "calls",
  "object": "sales-channel-management service.the eligibility orchestration implementation.eligibility presentation",
  "evidence": ["offer-package service/src/main/java/offer-package/service/the offer orchestration processor :1146"],
  "commit_sha": "abc123",
  "valid_from": "2026-11-10T00:00:00Z",
  "confidence": "observed"
}
```

Fact types to precompute from this investigation:

```json
{
  "edge": "caller to callee with file:line, e.g. the offer-package service offer-list retrieval to the channel-management service the eligibility engine, the channel-management service to ShopModular, modular to shopping the eligibility engine, shopping to the qualification service, the qualification service to the offer-management service eligible-offers query, the offer-management service to the offer DAO.offer lookup",
  "table_map": "the base-offer entity to BASE_OFFER, the availability entity to OFFER_AVAIL, the version entity to OFFER_VRSN, Market to the market table via catalog JPA entities",
  "predicate": "ST equals ACTIVE, VRSN_STAT equals COMPLETE, EFCTV_DT lte effectiveDate, market in hierarchy, channel in chans",
  "rule": "the offer rules file 7001 allowlist, the eligibility-rule helper MvOfferRule false removes, Visibility V_LOB missing fails",
  "config": "SUPPRESS_ACCELERATED_OFFERS true removes accelerate tiers, PB2_OFFER_TIER_COUNT top-N",
  "negative": "offer-package service has zero the base-offer table references, proven 2026-11-10",
  "trace": "sessionId plus trackingId hop counts: the eligibility engine refs 12 to the qualification service groups 10 to price-info rows 8 to respMap 6"
}
```

## 3. Design patterns that cut lookup cycles

### 3.1 Registry pattern for negative evidence

Store `No files found` results as first-class facts with scope, query, and commit. The LLM checks the registry before scanning. Example: `negative.offer-package.base-offer` stops a repeat full-repo grep and saves ~20k tokens per incident.

```json
{"pattern": "negative-registry", "key": "base-offer-table in offer-package service", "result": "absent", "proof": "rg exit 1", "reuse": "all offer-list retrieval triages"}
```

### 3.2 Adapter pattern for JPA indirection

Expose `the base-offer entity.offer-number lookup` as `table BASE_OFFER where OFFER_NUM equals ?` through a `JpaAdapter` fact. The LLM never greps for `BASE_OFFER` string; it resolves entity to table via the adapter. Same for Criteria `offer-lookup implementation` to native `OFFER_BY_AVAILABILITY_ELIGIBILITY` SQL. This fixed the partial-search miss where modular the remote-data service hits shadowed the JPA primary path.

```json
{"pattern": "adapter", "entity": "the base-offer entity", "table": "BASE_OFFER", "queries": ["offer-number lookup", "offer lookup", "price-lock-offer lookup"]}
```

### 3.3 Snapshot pattern for runtime context

Freeze per-incident inputs that static code cannot provide: the channel-market config matrix flags, `RuleContext` with `V_*` plus `GCI`, the eligibility engine JSON with `locationCaps` plus `nodeName`, the remote-data service binds, Oracle row versions at `effectiveDate`, Drools fired rules, Redis payload hash. The LLM joins facts against the snapshot instead of guessing values.

```json
{"pattern": "snapshot", "sessionId": "abc", "the channel-market config matrix": {"SUPPRESS_ACCELERATED_OFFERS": true}, "ruleContext": {"V_LOB": null}, "rds_binds": {"offerNumbers": 12, "rowcount": 0}}
```

### 3.4 Facade pattern for chain traversal

Provide one `offer-list chain` facade returning the seven-hop path with evidence links, instead of seven separate reads of 2000+ line files. The LLM expands only the hop where counts drop. This turns 300k-token breadth search into one facade call plus one targeted read.

```json
{"pattern": "facade", "api": "offer-list chain(sessionId)", "returns": ["edges", "counts", "predicates", "rules", "configs"]}
```

### 3.5 Observer pattern for trace lineage

Emit `hop.count` events with `trackingId` at each `POST` boundary: the offer-package service, the channel-management service, modular, shopping, the offer-management service, the remote-data service. Persist as `trace` facts. The classifier finds the first count drop without re-reading service logs.

```json
{"pattern": "observer", "trackingId": "xyz", "hop": "the offer-management service.eligible-offers query", "in": 12, "out": 0, "reason": "VRSN_STAT != COMPLETE"}
```

### 3.6 Strategy pattern for fault classification

Encode the ordered classifier as data, not prose: session wiring first, then cache staleness, then config suppression, then Oracle predicates, then the offer-management service rules, then runtime health, then environment wiring. Each strategy returns `match plus evidence` or `pass`. The LLM executes strategies in order and reports the first match with citations.

```json
{"pattern": "strategy", "order": ["session", "cache", "config", "data", "rule", "runtime", "env"], "output": "primary plus alternates"}
```

## 4. LLM presentation format

Serve facts as compact JSON lines with stable IDs, not markdown dumps. Include `evidence` as file:line URIs, `confidence` as `observed` or `derived` or `inferred`, and `unknowns` explicitly. Demand the LLM cite `fact_id` for every claim. This prevents hallucinated file paths and forces grounding.

```json
{"fact_id": "pred.oa.st", "text": "the availability entity state must equal ACTIVE", "evidence": ["the offer DAO implementation :1450"], "confidence": "observed"}
{"fact_id": "unknown.the enterprise catalog.sql", "text": "the enterprise catalog native SQL outside workspace", "confidence": "unknown", "next_probe": "flashback query with binds"}
```

Chunk by question: `chain` chunk for path, `predicates` chunk for DAO, `rules` chunk for the offer-management service, `configs` chunk for the channel-market config matrix, `trace` chunk for counts. Each chunk fits in 2k tokens. The LLM loads only the chunk matching the triage step.

## 5. Fact generation pipeline

```text
Extractors run on merge: edge extractor via AST for calls, table-map extractor via JPA annotations, predicate extractor via SQL plus Criteria parser, rule extractor via DRL plus helper parser, config extractor via properties plus the channel-market config matrix schema
Validators check: every edge has file:line, every predicate has table plus column, every rule has inputs, every negative has rg proof
Publishers version facts by commit SHA and expire snapshots by TTL
Consumers are agent tools: getChain, evalPredicates, explainRule, diffConfig, joinHealth, classifyFault
```

New code without facts fails CI. Stale facts expire rather than mislead. Unknowns remain explicit with a `next_probe` suggesting the deterministic collector to run: the remote-data service bind logger, RuleContext dumper, the channel-market config matrix snapshotter, flashback querier.

## 6. Token math

```text
Before: 7 services times 200 lines avg skim plus 4 full orchestrator reads plus 7 subagents ~= 300k tokens per deep triage
After: facade chain 1k plus predicates 2k plus rules 2k plus config snapshot 1k plus trace 1k plus classifier 1k ~= 8k tokens per triage
Savings come from precomputed joins: entity to table, edge to evidence, predicate to row, rule to missing fact, config to suppression
```
