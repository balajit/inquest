# offer-list retrieval to the base-offer table — Tool and Resource Log

## Deterministic tools used

All tool calls were scoped to `the analyzed checkouts root` to avoid filesystem-wide search.

```text
read the analyzed checkouts root — inventory the analyzed estate repos, 26 entries, 18 the analyzed estate matches
glob **/*offer*package* — located offer-package service
glob **/loyalty offer service/src/**/*.py — eliminated the loyalty service Python path, confirmed Java Quarkus path is primary
read offer-package service — confirmed Quarkus service layout, AGENTS.md, src/, docs/
grep offer-list retrieval in offer-package service — found the offer-package entry resource :91, the offer orchestration processor :456, the offer-data cache handler :266
grep the base-offer table in offer-package service — result: No files found, critical negative evidence
read the offer-package entry resource — full 294 lines, entry POST /offers/retrieve
read the offer orchestration processor offset 456 limit 250 and offset 1110 limit 200 — cache check, the channel-management service the eligibility engine call, shopping-offer list node validation
grep eligible-offers processing|the modular-shopping service|OfferManagementService|the eligibility engine|RestClient — mapped downstream fan-out
glob src/main/java/offer-package/service/handler/Java source files — enumerated handlers
read the offer-data cache handler limit 350 — confirmed offer-list retrieval is Redis/S3 cache read, not JDBC
read the modular-shopping REST client — enumerated offer-priority retrieval, discount-offer retrieval, offer-metadata retrieval, base-offer-by-type retrieval
read the modular-shopping handler — confirmed OAuth MicroProfile REST client wrappers
read the modular-shop DAO limit 150 — captured base-offer-details retrieval SQL with BASE_OFFER, the base-offer table, the product-spec table
grep the base-offer table across repos — found modular-shopping service, bulk service, premium service, remote-data service, the catalog connector library, catalog exporter
read the catalog-reference DAO — captured SELECT bo.offer_num FROM base_offer bo queries
read the remote-data query DAO limit 200 — captured JOIN base_offer in priorities and discounts queries
read the shared DAO base — captured shared postForEntity("/run-query", ...) gateway
read the remote-data controller — confirmed POST /remote-data/run-query entry
bash rg -l eligibility presentation in sales-channel-management service — located the channel-management service REST/SOAP controllers, the channel-management service implementation, eligibility presentation canonical interface
bash rg eligibility presentation|Shopping|the enterprise catalog in the channel-management service impl — confirmed enterprise-catalog.shopping.types dependency
read sales-channel-management service canonical the analyzed module — confirmed interface boundary
bash rg ShoppingService|shopping the eligibility engine config — confirmed ShoppingService.eligibility presentation.readTimeout in channel-management-config.properties
```

## Agent resources used

```text
AGENTS.md in offer-package service — offer retrieval flow, downstream dependency table, Quarkus/Drools/Redis/S3 stack, safe/ask-first/never boundaries
AGENTS.md in modular-shopping service — modular presentation flow, the remote-data service via the remote-data REST client POST /run-query, the channel-market config matrix/the catalog pricing feed integrations
AGENTS.md in remote-data service — Oracle via NamedParameterJdbcTemplate, ojdbc8, queryId cache, IN-clause partitioning
AGENTS.md in sales-channel-management service — POST /sales/present-eligible entry, EBI/Shopping connectors, the channel-market config matrix Oracle DB
docs/architecture-brief.md in offer-package service — sequence Caller->ALB->the offer-package service->OPR->OP, endpoint table for /offers/retrieve, /offers/v3/retrieve, /offers/graphql
```

## Source files as evidence

```text
offer-package service/src/main/java/offer-package/service/the offer-package entry resource :91-112
offer-package service/src/main/java/offer-package/service/the offer orchestration processor :456, 616, 646, 1146, 1154
offer-package service/src/main/java/offer-package/service/handler/the channel-management service helper :79-80
offer-package service/src/main/java/offer-package/service/handler/the offer-data cache handler :266-288
offer-package service/src/main/java/offer-package/service/rest/client/the modular-shopping REST client :30-55
offer-package service/src/main/java/offer-package/service/rest/handler/the modular-shopping handler :41-117
modular-shopping service/src/main/java/modular/shopping/service/data/dao/the modular-shop DAO :76-142
modular-shopping service/src/main/java/modular/shopping/service/data/dao/the remote-data query DAO :71-105, 136-198
modular-shopping service/src/main/java/modular/shopping/service/data/dao/the catalog-reference DAO :26-28, 64-66
modular-shopping service/src/main/java/modular/shopping/service/data/dao/the shared DAO base :90
modular-shopping service/src/main/java/modular/shopping/service/handler/the shopping service handler :39-44
remote-data service/src/main/java/remote-data/controllers/the remote-data controller :33-36
sales-channel-management service/src/main/java/sales-channel-management/controllers/the channel-management REST controller — POST /sales/present-eligible
sales-channel-management service/src/main/resources/channel-management-config.properties:928
```

## Queries that failed usefully

```text
grep offer-package across repos — exceeded 64KB JSON record, forced narrower glob plus scoped grep
grep the base-offer table in offer service — No files found, eliminated wrong service
glob **/SalesManagementServiceJava source files in offer-package service — No files found, proved handler lives in external commerce-internal-domain library
grep the base-offer table in sales-channel-management service — No files found, proved the channel-management service also delegates
```
