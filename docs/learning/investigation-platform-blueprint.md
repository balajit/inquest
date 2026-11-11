# Investigation Platform Blueprint — From 300k-Token Manual Trace to Deterministic Triage

## 1. Recap of what was done

Three assignments were executed in one session with explicit permission to access `the analyzed estate` repos.

```text
Phase 1 — offer-list retrieval to the base-offer table trace:
read the analyzed checkouts root, glob offer-package service, grep offer-list retrieval, grep the base-offer table in offer-package service = No files found,
read the offer-package entry resource :91, read the offer orchestration processor :456, read the offer-data cache handler :266,
read the modular-shopping handler plus RestClient, read the modular-shop DAO, the remote-data query DAO, the catalog-reference DAO, the shared DAO base,
read the remote-data controller :33, trace the channel-management service eligibility presentation via the channel-management service helper :79

Phase 2 — primary pickup correction after user feedback modular is enrichment only:
traced the channel-management service the eligibility orchestration implementation :165 via the modular-shop connector :25 to modular-shopping service the modular-shopping service implementation :165,
to the shopping service handler :39 POST /present-eligible,
to shopping service the offers controller :31 to the shopping orchestration implementation :2135 eligibility presentation,
to the qualification helper :363 qualification-association query to the offer-management REST proxy :416 eligible-offers query,
to offer-management service the offer-management service implementation :2453 eligible-offers query to the offer-management service implementation :1271 offerDao.offer lookup,
to the catalog connector library the offer DAO implementation :579,657,882 via the base-offer entity :66 @Entity to Oracle BASE_OFFER family

Phase 3 — why Service offer not presented:
4 parallel explore subagents covered the offer-package service suppression, the offer-management service eligibility-applicability-visibility, DAO temporal-market-channel predicates, the channel-management service-shopping filters,
then 3 parallel subagents covered Drools-pricing-content-discount failures, session-cart-market-device-the recommendation service-the recommendation service gates, the offer-management service cache-synthetic-campaign-bundle nuances
Outputs: service-offer-not-presented-reasons.md with 9 families plus service-offer-not-presented-reasons-supplement.md with 5 more families
```

## 2. Search effort metrics

```text
Repos in scope: 20 the analyzed estate directories under the analyzed checkouts root
Java files touched by deterministic reads:
offer-package service 127, modular-shopping service 173, sales-channel-management service 532,
shopping service 399, offer-management service 136, the catalog connector library 105, commercial service 112
Total service-layer Java in path: ~1584 files, plus catalog JPA entities entities, plus WSDLs, plus properties
Largest files read: the offer orchestration processor 4952 lines, the eligibility orchestration implementation 2692 lines,
the shopping orchestration implementation 3845 lines, the offer-management service implementation 5701 lines, the base-offer entity 2134 lines, the offer DAO implementation ~1600 lines
Grep operations: offer-list retrieval, the base-offer table, offer-package, eligibility presentation, the offer DAO, the base-offer entity, the qualification helper, plus scoped variant greps
Documents produced: 6 markdown files, 453 lines total in the analyzed checkouts root
Token cost driver: broad rg across the analyzed estate plus full-file reads of 2000+ line orchestrators plus 7 subagent fan-outs
Stated session cost: ~300k tokens
```

## 3. Why manual tracing is expensive

Manual investigation pays for negative evidence. The `No files found` for `base_offer` in `offer-package service` is as valuable as a hit but costs a full scoped scan. JPA hides `BASE_OFFER` behind `the base-offer entity`, so string search misses the primary path until `the offer DAO`, `offer lookup`, and `the qualification helper` are joined. Cache-first logic in `the offer orchestration processor :595-658` means static code cannot distinguish stale Redis from missing Oracle rows without `sessionId`, `trackingId`, `newMarketRefId`, `channelName`, and `effectiveDate`. the channel-market config matrix flags, Drools `the offer rules file`, and `V_*` visibility context are runtime values, not source constants. Each production incident therefore re-reads the same 1500+ files.

## 4. Platform goal

An agent triage that takes `sessionId plus trackingId plus timestamp` and pinpoints one of: originating service fault, upstream data miss in Oracle base-offer-table family, configuration suppression via the channel-market config matrix or feature flag, runtime dependency failure via OAuth or timeout or circuit breaker, or environment drift via market hierarchy or channel wiring. The agent must cite service, file:line rule, SQL predicate or rule name, and the missing input that caused exclusion.

```mermaid
graph TD
    A[Incident sessionId/trackingId] --> B[Trace collector]
    B --> C{Cache hit?}
    C -- Yes --> D[the offer-package service cache explainer]
    C -- No --> E[the eligibility engine chain reconstructor]
    E --> F[DAO predicate evaluator]
    F --> G[Rule explainer]
    G --> H[Config snapshot diff]
    H --> I[Fault classifier: service/data/config/runtime/env]
    I --> J[Pinpoint + remediation hint]
```

## 5. Deterministic logic to build

### 5.1 Code graph index

Build a precomputed index over all `the analyzed estate` repos mapping endpoint to handler to DAO to table. Nodes are REST `POST /offers/retrieve`, `POST /sales/present-eligible`, `POST /modular/present`, `POST /present-eligible`, `POST /offer-management/query-eligible`, `POST /remote-data/run-query`, and JPA `select o from the base-offer entity`. Edges are `offersProcessor.eligible-offers processing`, `eligibility-presentation execution`, `modular presentation`, `modular-presentation call`, `qualification-association query`, `eligible-offers query`, `offerDao.offer lookup`. This replaces broad `rg` with indexed traversal and cuts 80 percent of tokens. Update the index on every merge to `main`.

### 5.2 Negative-evidence registry

Record proven non-paths: `offer-package service` has zero the base-offer table references, `sales-channel-management service` has zero the base-offer table SQL, `commercial service` uses `the base-offer entity` entity not raw SQL. The agent checks this registry first instead of re-scanning. Each entry stores scope, query, timestamp, and commit SHA.

### 5.3 JPA-to-table resolver

Map `the base-offer entity` to `BASE_OFFER`, `the availability entity` to `OFFER_AVAIL`, `the version entity` to `OFFER_VRSN`, `Market` to the market table via `catalog JPA entities` annotations plus `NamingStrategy`. Without this, the base-offer table string search misses the primary pickup. The resolver must also expand Hibernate filters `baseOfferOfferVersion` and `pricePriceValue` with `today=effectiveDate`, and Criteria joins for market hierarchy, channel via `the availability-channel binding table`, and eligibility via `ELIGIBILITY_RULE`.

### 5.4 SQL predicate extractor

Parse `the offer DAO implementation` builders `offerAvailStatus`, `allOffersForChannelMktSQL`, `offersByOfferTypeSQL`, `filterOffersByAvail`, `allOffersForChannelSQL`, `allOffersFromEligibility`, plus Criteria `offer-lookup implementation`, into structured predicates: `ST`, `VRSN_STAT`, `STRT_DT`, `EFCTV_DT`, `END_DT`, max-effective-date subquery, max-market-level subquery, channel `IN`, `custStat`, `custType`, `campaignCode`, `bundle`, `promo`, `autoQualify`, `intention`. Each predicate becomes a checkable assertion against a live row.

### 5.5 Rule explainer

Load `the offer rules file` rules `7001-7009` and `8001`, `the eligibility-rule helper`, `the applicability-rule helper`, `the visibility service helper`, and `the rule-context builder` into a rule catalog. Each rule records inputs: `MvOfferRule SERVICE_OFFER_NUMBER`, `DELTA_MRC`, `minimumPrice`, `credit-tier LOS`, `MvTargetedRule`, `V_LOB`, `V_PACKAGE_*`, `V_PRODUCT_TIER`, `GCI AMC_*`, `LOCATION_CAPS`. The explainer takes a `the eligibility request` plus `RuleContext` snapshot and returns which rule evaluated false and which context fact was missing. Missing `GCI` or `V_*` must be reported as context-provider failure, not offer-data failure.

### 5.6 Config snapshot service

Capture per `sessionId`: the channel-market config matrix `channel-market configs` including `SUPPRESS_ACCELERATED_OFFERS`, `SUPPRESS_RELATIVE_AND_DELTA_PRICING`, `ENABLE_XM_JOURNEY_SELECTION`, `MPD_EXCLUDED_LOBS`, `ALLOW_LOB_DOWNGRADE`, plus `application-feature.properties` LOB weights, `PB2_OFFER_TIER_COUNT`, `PB2_CONTRACT_TIER_COUNT`, plus `enterprise-catalog.shopping.*` flags `eligibilityOn`, `enable-async-eligibility-query`, `redis.enabled`, plus `the enterprise catalog.offer-management.*` flags `redis.enabled`, `cache.dbOnly`, `async-qualification-query enabled`, `eligibility-query.perf.enabled`. Triage diffs incident snapshot against golden snapshot for that channel and market. A suppression match classifies as configuration, not data.

### 5.7 Runtime dependency health join

Join incident timestamp with: OAuth token issuance for `modularServiceOauthToken`, `shoppingOauthToken`, `scmsOauthToken`; REST timeouts and `ApplicationException` codes `MODULAR_SERVICE_*_ERROR`, `SHOPPING_SERVICE_ERROR`, `QRO_SERVICE_ERROR`; Hystrix and circuit-breaker opens; Redis and S3 read and write latencies; Kafka log-shipping gaps. A null `authorizationToken` or caught-exception-returns-null in `the pricing service handler`, `the recommendation data handler`, or `the shopping service handler` classifies as runtime, not eligibility.

### 5.8 Data row reconstructor

Given `offerNumber`, `newMarketRefId`, `channelName`, `customerStatus`, `customerType`, `effectiveDate`, fetch the exact `base_offer` row plus joined `offer_vrsn` max-effective row, `offer_avail` winning market-level row, and `elig` winning row. Show which predicate failed: state, version status, date window, market hierarchy, channel binding. This turns `hasEffectiveEligibility==false` and `getEffectiveOfferAvailability==null` from guesses into row evidence. Requires read-only replica access with `effectiveDate` bound to incident time, not `sysdate`.

### 5.9 Trace correlator

Stitch `x-tracking-id`, `sourceServerId`, `sourceSystemId`, `timestamp` across the offer-package service to the channel-management service to modular to shopping to the offer-management service to the remote-data service to Oracle. Each hop logs `sessionId`, `offerNumbers`, `queryId`, and `record count`. The correlator builds the shopping-offer list lineage: the eligibility engine `shopping-offer references` count, the qualification service `relatedOfferGroups` count, `offer lookup` row count, the offer-package service `price-info rows` count, final `respMap` count. A drop between two counts pinpoints the service. Missing `trackingId` propagation is itself a finding.

### 5.10 Fault classifier

Apply order: session and opportunity null equals service wiring; cache hit with stale payload equals runtime cache; the eligibility engine `shopping-offer list` null with messages equals upstream data; Drools `keysToBeRemoved` hit equals configuration; `OFFERS_WITH_NO_CONTENT` equals content data; Oracle predicate fail equals catalog data; OAuth null or timeout equals runtime; market hierarchy parent-walk miss equals environment; channel `ALL_CHANNELS` mismatch equals environment wiring. The classifier outputs one primary plus ranked alternates, never a silent multi-cause tie.

## 6. What would reveal the unguessed parts

The current trace cannot answer: live the channel-market config matrix values at incident time, live `RuleContext` with `V_*` and `GCI` facts, live the eligibility engine request JSON with `locationCaps`, `nodeName`, `houseDropType`, and `operationalParams`, live the remote-data service bind values for `:offerNumbers`, `:newMarketId`, `:effectiveDate`, live Oracle `EFCTV_DT` window versus `sysdate`, live Drools execution trace for `7001-8001`, live `trackingId` fan-out counts, and live Redis `the offer-package response` payload. To close these, build: request-response recorder at each `POST` boundary with PII redaction; the channel-market config matrix snapshot on every `offer-list retrieval`; RuleContext dump on every `eligible-offers query`; the remote-data service query logger with binds and row counts; Oracle flashback query for `effectiveDate`; Drools audit listener for fired rules; trackingId lineage store. Each is a small deterministic collector. Together they let the agent prove rather than infer.

## 7. Build order

```text
1 Code graph index plus negative-evidence registry — kills repeat 300k scans
2 Trace correlator plus request recorder — gives session lineage and counts
3 Data row reconstructor plus SQL predicate extractor — proves Oracle排除 versus service filtering
4 Config snapshot plus the channel-market config matrix diff — separates configuration suppression from data miss
5 Rule explainer plus RuleContext dump — separates visibility and eligibility from availability
6 Runtime health join plus fault classifier — separates OAuth, timeout, cache, and circuit-breaker faults
7 JPA-to-table resolver plus market-hierarchy walker — covers MDU, complex, bundle, campaign, intention long tail
```
