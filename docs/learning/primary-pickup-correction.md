# offer-list retrieval to the base-offer table — Primary Pickup Correction (Supersedes Partial Search)

## Correction accepted

You are correct. The first trace stopped at enrichment. `modular-shopping service` validates and enriches. It does not originate eligible offers.

## Full primary chain

```text
offer-package service the offer-package entry resource :91 POST /offers/retrieve
  -> the offer orchestration processor :456 eligible-offers processing
  -> the channel-management service helper :79 eligibility-presentation execution
  -> sales-channel-management service the eligibility orchestration implementation :165, the modular-shop connector :25 modular presentation
  -> modular-shopping service the modular-shopping service implementation :165 modular presentation
  -> the shopping service handler :39 modular-presentation call POST /present-eligible
  -> shopping service (shopping service) the offers controller :31 eligibility presentation
  -> the shopping orchestration implementation :2135 eligibility presentation
  -> the qualification helper :363,529 qualification-association query
  -> the offer-management REST proxy :416 eligible-offers query
  -> offer-management service (offer-management service) the offer-management service implementation :2453 eligible-offers query, 1271 offer lookup
  -> the catalog connector library the offer DAO implementation :579,657,882 offer-number lookup, offer lookup
  -> catalog JPA entities the base-offer entity :66 @Entity, SINGLE_TABLE inheritance (Oracle BASE_OFFER family)
  -> Oracle base-offer + offer-version + offer-availability + market + channel tables via Hibernate Criteria + native SQL
```

## Deterministic proof of the base-offer table read

```text
the offer DAO implementation :149 OFFER_PRIORITY_QUERY select op.prod_tier from offer_priority op, base_offer bo where bo.id = op.base_offer_id
the offer DAO implementation :219 allOffersForChannelSQL SELECT DISTINCT bo.offer_num FROM channel c, offer_avail oa, offer_avail_channels oac, base_offer bo, offer_vrsn ov1
the offer DAO implementation :285 BASE_OFFER_BY_OFFERNUMS select bo from the base-offer entity bo where bo.offerNumber in (:offerNums)
the offer DAO implementation :579 offer-number lookup select o from the base-offer entity o where o.offerNumber = ?
the offer DAO implementation :657 offer lookup offer-lookup implementation via Hibernate Criteria on the base-offer entity.class
the offer DAO implementation :882 offer lookup offer-lookup implementation by offerId + effectiveDate + market
the offer-management service implementation :1266 offer-number lookup result = offerDao.offer-number lookup(offerNumber)
the offer-management service implementation :1271 daoResults = offerDao.offer lookup(offerId, effectiveDate, market)
the shopping orchestration implementation :2292 offerDao.price-lock-offer lookup(offerNumbers)
the shopping orchestration implementation :2429 getOfferDao().offer-number lookup(shoppingOfferReference.getOfferId())
the qualification helper :416 offersRestProxy.eligible-offers query(qeoReq)
the qualification helper :683 offerDao.offer-number lookup(hsdOfferNumbers)
the base-offer entity :66 @Entity, 104 BASE_OFFER_NAME_IDX, 957 OFFER_VRSN filter, 1121 BASE_OFFER_CONTRACTS, 1869 BASE_OFFER_SERVICE_DEPTS
the shopping DAO :74 offer-number lookup -> offerDao.offer-number lookup
```

## What modular-shopping service actually does

`the modular-shopping service implementation :231 eligibility response = the shopping service handler.modular-presentation call(...)` is the primary fetch. Lines 233-267 then run enrichment in parallel: `discount-processing task`, `EDP price fetch`, `fetch-and-persist offer metadata`, `modular-shop DB service.offer-details retrieval`. Those enrichment DAOs hit the base-offer table via the remote-data service `POST /run-query`:

```text
the modular-shop DAO :78 base-offer-details retrieval FROM BASE_OFFER po, BASE_OFFER_PROMO bop, base_offer bo
the remote-data query DAO :73 JOIN base_offer bo ON bo.id = op.base_offer_id
the catalog-reference DAO :26 SELECT bo.offer_num FROM base_offer bo
the shared DAO base :90 the remote-data REST client.postForEntity("/run-query", ...)
the remote-data controller :33 POST /remote-data/run-query -> Oracle JDBC ojdbc8
```

## Bulk parallel path

`the eligibility orchestration implementation :1809 bulk presentation` via `the bulk-shop connector :38` to `bulk service the bulk-shop DAO` which also queries the base-offer table via the remote-data service. Same pattern as modular enrichment, not primary residential pickup.

## Why the first search was partial

Scoped `grep the base-offer table` in `offer-package service` correctly proved no direct DB access. Scoped `grep the base-offer table` across `the analyzed estate` surfaced the remote-data service enrichment first because those SQL strings contain literal the base-offer table. The JPA path hides the table name behind `the base-offer entity` entity and Hibernate naming strategy, requiring `offer-number lookup`, `offer lookup`, `the offer DAO`, `the qualification helper`, and `the offer-management service implementation` traversal to uncover. Agent breadth-first search plus deterministic `rg` for `the offer DAO`, `the base-offer entity`, and `qualification-association query` closed the gap.
