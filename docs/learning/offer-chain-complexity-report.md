# offer-list retrieval to the base-offer table — Complexity Report: Agents plus Deterministic Tools for Production Investigation

## Answer: how offer-list retrieval gets offers from base_offer

`offer-list retrieval` in `offer-package service` does not query the base-offer table directly. Scoped `grep the base-offer table` in `offer-package service` returns `No files found`. All the base-offer table access is delegated downstream and rehydrated through cache plus service fan-out.

```mermaid
graph TD
    A[Client POST /offers/retrieve<br/>the offer-package entry resource :91] --> B[the offer orchestration processor.eligible-offers processing<br/>the offer orchestration processor :456]
    B --> C{Cache hit?<br/>the offer-data cache handler.offer-list retrieval<br/>Redis/S3}
    C -- Yes --> D[Return the offer-package response]
    C -- No --> E[the channel-management service eligibility presentation<br/>the channel-management service helper :79]
    E --> F[SalesChannelManagementService<br/>POST /sales/present-eligible]
    F --> G[the enterprise catalog<br/>enterprise-catalog.shopping.types<br/>Oracle the base-offer table]
    B --> H[the modular-shopping service<br/>offer-priority retrieval/discount-offer retrieval/offer-metadata retrieval]
    H --> I[RemoteDataService POST /run-query<br/>the remote-data controller :33]
    I --> J[(Oracle catalog DB<br/>the base-offer table, the version table, the availability table, market)]
    B --> K[Shopping/the offer-management service/Pricing/the loyalty service/Content<br/>enrichment + Drools + pricing]
    K --> D
```

## End-to-end flow with evidence

Entry is `the offer-package entry resource :91-112` with `POST /offers/retrieve`, `the request-ID validator.validate request ID`, then `offersProcessor.eligible-offers processing`. Processor is `the offer orchestration processor :456` with session, cart, `eligibility-request params`, Redis `the offer-data cache handler.offer-list retrieval` at lines 616, 646, 657, then live the eligibility engine at line 1146 via `the channel-management service helper.eligibility-presentation execution`. Helper is `the channel-management service helper :79-80` delegating to `the sales-management service handler.eligible-offers retrieval`. the channel-management service exposes `POST /sales/present-eligible` in `the channel-management REST controller` and implements orchestration in `the channel-management service implementation` with `enterprise-catalog.shopping.types.*`, configured with `shopping service.eligibility-presentation.read-timeout` in `channel-management-config.properties:928`. The returned `shopping-offer list` node is validated at `the offer orchestration processor :1154`, then enriched with modular-shopping service calls defined in `the modular-shopping REST client :30-55` and wrapped in `the modular-shopping handler :41-117`.

## Where base_offer is actually read

The estate-visible the base-offer table reader is `remote-data service` fronted by `POST /remote-data/run-query` in `the remote-data controller :33-36`, executed via `NamedParameterJdbcTemplate` with `ojdbc8` against the Oracle catalog datasource. Callers build parameterized SQL and post it as `the remote-data query request`.

```text
the modular-shop DAO :78-92 — SELECT po.offer_num, bo.prim_ind, p.prod_num FROM BASE_OFFER po, BASE_OFFER_PROMO bop, base_offer bo, offer_product_spec prod_spec, prod p WHERE po.offer_num IN (:offerNumbers)
the modular-shop DAO :136-142 — SELECT bo.offer_num base_offer_ref, co.offer_num comp_offer_ref FROM base_offer bo, comp_offer_base_offers cobo, base_offer co WHERE bo.id = ov.base_offer_id
the remote-data query DAO :73-79 — SELECT ... bo.offer_num base_offer_ref FROM offer_priority op JOIN base_offer bo ON bo.id = op.base_offer_id JOIN market m
the remote-data query DAO :138-143 — SELECT ... FROM OFFER_AVAIL oa JOIN base_offer bo ON bo.id = OA.OFFER_ID JOIN offer_vrsn ov
the catalog-reference DAO :26-28 — SELECT bo.offer_num offerNumber FROM base_offer bo WHERE bo.offer_num IN (:offerNumbers)
the shared DAO base :90 — the remote-data REST client.postForEntity("/run-query", the remote-data query response.class, request)
```

## Why this is complex for production debugging

A single `offer-list retrieval` spans four repos, two protocols, three persistence layers, and zero local SQL. The request path crosses Quarkus JAX-RS to Spring Boot the channel-management service to the enterprise catalog to Oracle, plus parallel fan-out to modular-shopping service, shopping service, pricing-service, content, Drools, Redis, and S3. Cache-first logic in `the offer orchestration processor :595-658` means production issues are often stale Redis/S3 `the offer-package response`, expired `ELIGIBILITY_ORDER_TYPE`, or preload short-circuit at line 1169, not database errors. Deterministic file search proves absence quickly, but absence does not explain runtime behavior without correlated sessionId, trackingId, market, channel, and effectiveDate. SQL is string-built in DAOs and executed remotely, so local static analysis cannot show bind values, partition splits for Oracle 900-element IN limits, queryId caching, or optimizer plans. the enterprise catalog SQL is outside the analyzed estate, creating an explicit unknown between the channel-management service and the base-offer table.

## What agents plus deterministic tools solve well

Agents excel at breadth-first inventory across `the analyzed estate`, negative-evidence pruning, and cross-repo join of entry, processor, handler, client, DAO, and controller. Deterministic tools excel at exactness: scoped `grep` for `base_offer` with zero hits, `glob` for service layout, `read` with offsets for 4952-line processors, `rg -l` for the eligibility engine implementations, and `AGENTS.md` plus `architecture-brief.md` for downstream tables and auth patterns. The combination pins the boundary fast: offer-package service never touches Oracle, modular-shopping service always goes through the remote-data service, the remote-data service always goes through JDBC. This prevents the common production mistake of adding logging or indexes in the wrong service.

## What remains hard even with both

Versioned SOAP WSDLs, the channel-market config matrix channel/market configs, Drools `the offer rules file`, LOB weight maps, and header-propagated `trackingId` create combinatorial reproduction burden. A production `offer-list retrieval` failure requires live correlation of the channel-management service the eligibility engine response, modular the remote-data service query, Redis key `sessionId+campaignCode`, S3 persistence flags, and Oracle the version table effective-date windows. Static code cannot prove which the base-offer table row was active at incident time. Recommendation for production triage is to log `sessionId`, `newMarketRefId`, `channelName`, `offerNumbers`, the remote-data service `queryId`, and `OV.EFCTV_DT` window on every `offer-list retrieval`, and to trace with `x-tracking-id` across the offer-package service to the channel-management service to the remote-data service to Oracle.

## Complexity scorecard

```text
Repo span: offer-package service plus sales-channel-management service plus modular-shopping service plus remote-data service plus the enterprise catalog (external)
Hop count: client to the offer-package service to the channel-management service to the enterprise catalog plus the offer-package service to modular to the remote-data service to Oracle plus the offer-package service to pricing/content/the loyalty service
Persistence surfaces: Redis plus S3 plus Oracle the base-offer table plus the channel-market config matrix plus DocumentDB
Failure modes: cache hit with stale offers, preload early return, the eligibility engine missing shopping-offer list node, the remote-data service IN-clause split, Oracle version-date mismatch, OAuth scope expiry, Drools rule suppression
Deterministic confidence: high for no-direct-DB claim, high for the remote-data service SQL shapes, medium for the channel-management service-to-the enterprise catalog SQL (external), low for production row-level causality without live trace
```
