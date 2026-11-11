# Why a Service offer is not presented — Supplement (there is more)

## 10. Drools offerRules kill list

```text
offer-package service src/main/resources/rules/the offer rules file:13 rule 7001 LEVEL_5 Plan7 new non-agent removes mobileKeys not in allowlist
the offer rules file:32 rule 7002 LEVEL_5 Plan7 new agent allowlist plus <PLAN-A>
the offer rules file:51 rule 7003 LEVEL_5 Plan7 existing no-BTG non-agent
the offer rules file:70 rule 7004 LEVEL_5 Plan7 existing no-BTG agent
the offer rules file:89 rule 7005 LEVEL_5 Plan7 existing BTG non-agent also excludes <PLAN-B>
the offer rules file:108 rule 7006 LEVEL_5 Plan7 existing BTG agent
the offer rules file:127 rule 7007 LEVEL_5 non-Plan7 existing BTG allowlist
the offer rules file:146 rule 7008 LEVEL_5 non-Plan7 existing no-BTG
the offer rules file:165 rule 7009 LEVEL_5 non-Plan7 new
the offer rules file:184 rule 8001 LEVEL_6 all customers keeps only <PLAN-C>,<PLAN-D>
the offer-rules evaluator :48 itemsToBeRemoved.forEach(mobile price-info map::remove)
the rules evaluator :35 null context returns Set.of, no NLB rules applied
```

## 11. Pricing, content, discount, and downstream nulls

```text
the pricing service handler :30,42,54,67 blank auth token returns null, 33 catch returns null, the catalog pricing feed pricing vanishes
the eligible-offers processing handler :1050 mobile-plan retrieval exception sets emptyMap, process-catalog-pricing response null yields no mobile price-info rows
the content-mapping helper :228 COMPUTE_NO_CONTENT returns null, 261 generateLevelValue null not put
the offer utility :2738 CONTENT_SERVICE_FAILED OP-1013 plus OFFERS_WITH_NO_CONTENT OP-1014 WARNING
the eligible-offers processing handler :1007 offer-content retrieval null market/channel/affiliate or empty identifiers returns emptyMap
the discount engine handler :51 discountHolder null skips, 59 missing offerGroups or associatedOffers skips GraphQL, 74 null response leaves maps null, 118 catch swallows
the offer utility :595 applicablePromoIds empty removes SERVICE_PLAN_PROMO
the analyzed estate's shopping service handler :55 blank shopping token returns null, 62 empty offerNumbers returns null, 50 ELF failure throws SHOPPING_SERVICE_ERROR
the modular-shopping handler :52 offer-priority retrieval failure throws, 57 blank token throws AUTH_TOKEN_ERROR, 136 base-offer-by-type retrieval catch returns null
the recommendation data handler :35,52 null token returns null, 41 catch returns null, the recommendation services recommendations missing
the session service handler :72 getSalesConfigBySession catch returns empty list
the eligible-offers processing handler :526 related-offers query response null aborts, 567 empty fullServiceOfferNumbers aborts, 352 empty maps throw V2_GET_ELIGIBLE_OFFERS_PROCESSING_ERROR
```

## 12. Session, opportunity, cart, market, and location gates

```text
the eligibility orchestration implementation :188 tpkeSession null or opportunity null throws OPPORTUNITY_NOT_FOUND SALESCHANNELMANAGEMENT-5028
the eligibility orchestration implementation :191 isCppMaskedSession throws NEW_SESSION_REQUIRED
the eligibility presentation handler :133 bulkNoComplexId Y returns BULK_ACCT_NO_COMPLEX message, no offers
the eligibility request validator :38 sessionId null only allows agentId alternate path
the channel-management connector helper :110 locationId null or COMMERCIAL_DUMMY_LOCATION_ID returns null caps
the eligibility orchestration implementation :211 locationRef null, 1501 houseDropType omitted, 2102 nodeName and dropType omitted
the offer utility :434 locationCaps empty or without MOBILE_CATALOG disables XM offers
the eligibility presentation utility :152 capabilityList empty returns null, no capabilities to match
the eligibility orchestration implementation :1486 proximitySearch gates WIRELESS caps plus SUPPRESS_XM_LOB
the offer-package resource helper :58 validateDeviceDetails null throws INVALID_REQUEST
```

## 13. Bulk, restart, existing, proximity, university, and device selection

```text
the offer orchestration processor :550 isBulkLocationType, 556 isRestartCustomer, 1215 isExistingCustomerScenario
the offer orchestration processor :1351 bulk skips the recommendation service recommendations, 2504 bulk upserts BULK_ZERO
the shopping orchestration implementation :2311 isDigitalBulkFlow when CONNECTED_BUILDING LOCATION_TYPE BULK
the eligibility-query helper :952 SYNTHETIC_OFFER dropped on first-party channels, 1897 first-party channel skips SYNTHETIC_OFFER
the channel-management operation utility :14177 Check for University Offers, the channel-management REST controller :101 setUniversity
the offer orchestration processor :4054 device or mobile-tablet offerFilters change default plan selection
```

## 14. the offer-management service cache, product match, synthetic, campaign, bundle, and channel nuances

```text
the offer-management service implementation :2632 qualification-query result null falls through to live qualification-association query, stale cache hides new the base-offer table rows
the qualification-query helper :260 Not found in Cache for query qualify, day-1 cache miss forces live path
the rule-data query helper no, the applicability-query helper :388 Did not find matching synthetic offer returns empty holder
the eligibility-query helper :755,1365,2493 same synthetic miss, no upgrades
the offer DAO implementation native OFFER_BY_AVAILABILITY_ELIGIBILITY inner joins require avail plus eligibility plus version rows, missing row excludes unlike Criteria LEFT_JOIN null-channel pass
the recommendation helper :46 ALL_CHANNELS versus versionChannel name must match or be ALL_CHANNELS
the qualification-query helper :220 channel null lazy load, the offer-management service implementation :2203 channel null throws offer-management-1001
the qualification-query helper :808 campaignCode filterByCampn, 832 promo mismatch continue, 842 missing offer intention continue
the service-request helper :64 market.getHierarchy walk, the qualification-query helper :692 parentMarket for policyMarket
the eligibility-rule helper :558 minimumPrice null stays so=false removed, the analyzed module:82 minimumPrice compare for ranking
the offer-management service implementation :1206 filterPresentationElements nulls presentationElements when not requested
```
