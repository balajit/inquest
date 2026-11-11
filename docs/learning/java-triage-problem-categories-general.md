# Generalized Triage Problem Categories for Java Projects

## How to read this doc

```text
The prior taxonomy was tied to one microservice chain. This doc keeps the same three loops but lifts each item to a Java primitive that recurs in Spring Boot, Jakarta EE, Quarkus, and Micronaut codebases. Use role names like controller, service orchestrator, JPA repository, integration client. Do not copy service-specific names into new incidents.
```

## Loop1 — Generic symptom categories

```text
1. Empty payload with HTTP 200 — controller returns messages-only map when domain list is null. Look for hasNonNull checks before respMap put plus early return. Distinguish user-visible no-results from backend exception.
2. Collapsed error code — many distinct upstream drops mapped to one ApplicationException code. Look for single throw after chained filters. Agent must unfold the collapse via hop counts.
3. Missing request context — service throws cannot-process when mandatory context params are empty. Look for request-param builder reading a document store by session key. Root is usually session miss, not business logic.
4. Tenant or customer-type divert — early return by customerType or tenantId routes to a different handler and skips the main pipeline. Look for equalsIgnoreCase on type plus return before eligibility.
5. Preload or preview short-stop — a preload flag hard-stops after fetch and skips pricing, discount, content, tax enrichment. Look for isPreloadFlow plus status-only response.
6. Stale cache reuse — cache hit on session plus campaign plus selections key returns prior response and skips live call. Look for sorted-selection equality plus key builder plus force-live flag. Payload hash drift is the signal.
7. Calculation faults — discount excluded by flag, fee added twice, delta overwrites absolute, sequence-1-only logic, minimum-price rule. Look for BigDecimal add paths, seq equals 1 guards, negate on change-type, suppress flags.
8. Content and metadata suppression — presentable rows hidden with no-content or provider-failed codes. Look for content-map merge returning empty plus the content service-style failed flag plus WARNING path.
9. Capability and journey gate — whole category vanishes when capability set lacks entry or journey flag is false. Look for LOCATION_CAPS style checks plus isEnabled flags plus LOS strip loops.
10. Top-N and suppression truncation — valid rows dropped by limit plus suppress-accelerated plus contract-tier counts. Look for limit numberOffers plus zero-contract plus zero-promo removal. No error is emitted.
11. Silent integration null — declarative client returns null or empty list on blank auth, timeout, or deserialization catch. Controller still returns 200. Look for blank-token guard returning null, catch-log-return-null, catch-return-emptyList.
12. Special-flow fork — transfer, bulk, move, suspend paths null out references or swap filter methods. Look for isDigitalBulkFlow style predicates plus forTransfer nulling plus suppress-offer setters.
13. Saga step blocked — submit or checkout halted by null prior-step translation plus needsWorkList plus worklist error codes. Look for cached-translation valid check on outlet groups plus skip-translation flags plus null workLists mapping to generic FATAL_ERROR.
```

## Loop2 — Generic cause categories mapped to Java primitives

```text
DATA — versioned, effective-dated, scoped row fails predicate.
Java shapes: JPA @Entity with ST and VRSN_STAT style columns, @FilterDef or @Where for ACTIVE plus COMPLETE plus EFCTV_DT, Criteria API equal plus lessThan plus max subquery, native SQL with IN channel list plus level equals max-level subquery, Flyway or Liquibase versioned reference data, soft-delete flag, tenant discriminator.
Differentiator: query the read replica with incident effective timestamp, not now. Rebind the same parameters. Row absent or status not ACTIVE or version not COMPLETE or window excludes timestamp or level not max-winner or channel not in list means DATA.

CONFIG — externalized flag flips the same row without code or data change.
Java shapes: Spring Cloud Config or Archaius or database-backed matrix service keyed by affiliate plus channel plus market plus customerType, @ConditionalOnProperty, SUPPRESS and ENABLE flags, application-feature properties for weights and counts, Drools or Easy Rules globals and salience rules.
Differentiator: snapshot incident matrix response versus golden. Flag flip reproduces the drop with identical DB rows means CONFIG. Stale snapshot means RUNTIME cache of config.

RUNTIME — live call would succeed but cache, async, or fallback hides it.
Java shapes: Spring Cache plus Redis plus Caffeine plus blob store keyed by session plus campaign, ObjectMapper readValue catch returning stale wrapper, CompletableFuture provider callables returning null on timeout, Resilience4j Retry plus CircuitBreaker fallback to null, @Async translation with hash mismatch.
Differentiator: compare cached payload hash and timestamp to live hop output. Force-live flag bypasses cache. Live success means RUNTIME. Check async error logs for provider-fetch failures.

ENV — inputs never reach the predicate.
Java shapes: MDC traceId plus sessionId missing, document store session miss, OAuth2 bearer blank, Feign or WebClient timeout, location or capability service null, downstream 200-with-empty-body, Kafka consumer lag, Hystrix open.
Differentiator: require traceId, sessionId, tenantId, timestamp, market scope, channel, effective date. Same binds pass in lower env plus row exists at flashback time means ENV.

CODE — predicate, format, or mutation bug with identical inputs.
Java shapes: SimpleDateFormat hh versus HH, Instant isAfter strict greater excluding equality, LocalDateTime versus SQL TO_DATE mismatch, List clear mutating caller state, Optional orElse null chain, BigDecimal seq filter, String hashCode as map key collision, feature-tier null dereference.
Differentiator: isolated replay of the predicate with incident binds. Format or boundary variant flips rowcount with identical snapshot means CODE.
```

## Loop3 — Generic agent tasks

```text
1. Correlation — stitch edge services via traceId and sessionId using Micrometer Tracing plus MDC plus gateway logs. Required keys are traceId, sessionId, tenantId, timestamp, domain key, scope key, channel. Missing hop means propagation-break. Output trace lineage fact with hop in-out counts.
2. Cache validation — check response cache by composite key plus preload flags plus translation validity plus content hash. Logic is force-live flag first, then sorted-selection equality, then composite-key lookup, then fallback-key lookup, else live. Output hit-stale, hit-valid, or miss-forcedLive with reason plus payload delta.
3. Count-drop walk — compare per-hop in-out counts from controller to orchestrator to rule engine to JPA repository to enrichment clients to response mapper. First drop pinpoints owning layer. No-drop with wrong amount goes to calculation path.
4. Predicate evaluation — parse Criteria API plus JPQL plus native SQL into asserts for status, version, window, max effective date, max-level scope winner, channel inclusion, customer attributes, campaign binding. Fetch versioned rows at incident timestamp. Emit one fact per predicate with evidence pointer.
5. Rule and config audit — eval order is suppression flags, then eligibility rules, then price rules, then context-provider null as provider fault, then content-data. Price branch verifies date-format bind, override versus fallback, single-apply of stacked adjustments, no-double-add of fees, sequence-aware relative pricing, content-failed flag.
6. Replay — re-execute with frozen snapshot binds on a read replica or Testcontainers seed. Match to incident means temporal or catalog gap. Mismatch means config or code drift. Never mutate. Use read-only explain endpoints plus cache-diff view.
7. Escalation — first-match classifier with primary plus ranked alternates, never silent tie. Order is session null to wiring, cache-hit-stale to runtime-cache, null plus messages to upstream-data, removal-keys to config, no-content to content-data, predicate fail to catalog-data, auth null or timeout or breaker to runtime, scope parent-miss to env. Persist lineage and emit remediation hint such as golden-diff, provider-fix, bind-fix, or cache-purge.
```

## Cross-loop flow

```mermaid
graph TD
    S[Generic symptoms] --> C{Generic cause}
    C -->|DATA| T4[Predicate eval]
    C -->|CONFIG| T5[Rule audit]
    C -->|RUNTIME| T2[Cache validation]
    C -->|ENV| T1[Correlation]
    C -->|CODE| T6[Replay]
    T1 --> T3[Count-drop walk]
    T2 --> T3
    T3 --> T4
    T4 --> T5
    T5 --> T6
    T6 --> T7[Escalation]
```

## Reuse checklist for any Java project

```text
Require traceId plus sessionId or emit inferred trace with recorder probe and stop.
Run cache validation before repository work.
Emit one fact per predicate with code pointer, commit SHA, and confidence.
Keep primary plus alternates. Preserve explicit unknowns with next probes such as versioned-row dump, rule-context dump, config snapshot, or bind log.
Prefer read-replica plus frozen timestamp over live re-query with now.
Treat null-returning integration clients as suspect until auth, timeout, and breaker state are verified.
```
