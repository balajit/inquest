# offer-list retrieval to the base-offer table — Thought Log

## Assignment

Trace how `offer-list retrieval` in `offer-package service` gets offers from `base_offer`.

## Step 1 — Inventory scope

Listed `the analyzed checkouts root` and confirmed 18 `the analyzed estate` entries. Formed hypothesis: `offer-package service` lives in `offer-package service`, the base-offer table is Oracle enterprise catalog table accessed via downstream services, not directly.

## Step 2 — Locate offer-package service

Used `glob **/*offer*package*` and found `offer-package service/docs/offer-package-architecture-brief.md` and `offer-package service/src/main/java/offer-package/service/the offer-package entry resource`. Confirmed JAX-RS entry `POST /offers/retrieve`.

## Step 3 — Read entry point

Read `the offer-package entry resource :91-112` and found `offer-list retrieval(the eligibility request) -> eligible-offers processing() -> offersProcessor.eligible-offers processing()`. Noted no SQL, no JDBC, only processor delegation plus ACP discount and response builder.

## Step 4 — Search offer-list retrieval inside offer-package service

Ran scoped `grep offer-list retrieval` in `offer-package service` and found `the offer orchestration processor :456 eligible-offers processing`, `the offer-data cache handler :266 offer-list retrieval(sessionId)` cache read, and `the eligible-offers processing handler :1227 offer-metadata retrieval`. Decided to read `the offer orchestration processor.eligible-offers processing` fully.

## Step 5 — Search the base-offer table inside offer-package service

Ran scoped `grep the base-offer table` in `offer-package service` and got `No files found`. This was the pivotal negative result. Concluded no direct Oracle access. Shifted to indirect downstream hypothesis.

## Step 6 — Read the offer orchestration processor.eligible-offers processing

Read `the offer orchestration processor :456-705` and `1110-1309`. Found cache-first pattern via `the offer-data cache handler.offer-list retrieval()` backed by Redis/S3, then live path via `the channel-management service helper.eligibility-presentation execution()` at line 1146. Noted `ModularPricing`, `cartService`, `eligibility-request params`, and `SHOPPING_OFFER_LIST` node check. Realized core offers originate from the channel-management service the eligibility engine, not local DB.

## Step 7 — Identify downstream clients

Listed `rest/client/` and `rest/handler/` and found `the modular-shopping REST client`, `the shopping REST client`, `the offer-management REST client`, `SPILRestClient`, `PricingServiceRestClient`. Read `the modular-shopping handler` and `the modular-shopping REST client` and confirmed enrichment calls: `offer-priority retrieval`, `discount-offer retrieval`, `offer-modifier retrieval`, `offer-metadata retrieval`, `base-offer-by-type retrieval`.

## Step 8 — Pivot to modular-shopping service DAOs

Searched `base_offer` across repos and found heavy hits in `modular-shopping service`, `bulk service`, `premium service`, `remote-data service`, `the catalog connector library`. Read `the modular-shop DAO :76-130 base-offer-details retrieval` with SQL joining `BASE_OFFER, BASE_OFFER_PROMO, base_offer, offer_product_spec, prod` and calling `the remote-data REST client.postForEntity("/run-query", ...)`. Read `the remote-data query DAO :71-105 remote-data priorities request` with `JOIN base_offer bo ON bo.id = op.base_offer_id` and `136-198 remote-data discounts request` with `JOIN base_offer bo ON bo.id = OA.OFFER_ID`. Read `the catalog-reference DAO :26-28 SELECT ... FROM base_offer bo`. Read `the shared DAO base :90 postForEntity("/run-query", ...)` as the shared the remote-data service gateway.

## Step 9 — Confirm the remote-data service gateway to Oracle

Read `remote-data service/src/main/java/remote-data/controllers/the remote-data controller :33-36 POST /remote-data/run-query`, plus `AGENTS.md` stating Oracle via `NamedParameterJdbcTemplate` with `ojdbc8`. Concluded the remote-data service is the deterministic SQL execution boundary for all the base-offer table queries.

## Step 10 — Trace the channel-management service the eligibility engine delegation

Read `the channel-management service helper :79-80 eligibility-presentation execution -> the sales-management service handler.eligible-offers retrieval`, `the offer orchestration processor :1146`, and the channel-management service `the channel-management REST controller POST /sales/present-eligible`, `the channel-management service implementation` with `enterprise-catalog.shopping.types.*`, and config `shopping service.eligibility-presentation.read-timeout`. Concluded the channel-management service delegates the eligibility engine to the enterprise catalog backed by Oracle the base-offer table. Exact the enterprise catalog SQL is outside the analyzed estate (closed the enterprise catalog), but the estate-proven the base-offer table path is via the remote-data service.

## Step 11 — Synthesize answer

Formed final chain: `offer-list retrieval` never touches `base_offer` directly; it rehydrates cached `the offer-package response` or builds it from the channel-management service the eligibility engine `shopping-offer list` plus modular-shopping service the remote-data service-backed enrichment, with the remote-data service as the only estate-visible `base_offer` reader. Recorded file:line evidence for report.

## Open unknowns

Shopping Service the enterprise catalog implementation SQL is not in `the analyzed estate`; the enterprise catalog Oracle access outside the remote-data service is inferred from `enterprise-catalog.shopping.types` and the channel-management service config, not directly read. No production DB credentials or live query plans were accessed.
