# Why a Service offer is not presented — Full Reason List

## 1. the analyzed estate's offer-package service flow short-circuits (offer-package service)

```text
the offer orchestration processor :500 BUSINESS customerType diverts to offer-by-line retrieval, skips eligible-offers processing
the offer orchestration processor :1154 the eligibility engine without shopping-offer list returns messages only, no Service offers
the offer orchestration processor :1163 OFFERS_MISSING OP-1000 when the eligibility engine has neither offers nor messages
the offer orchestration processor :1169 preload filter hard-stops after the eligibility engine, returns PRELOAD_COMPLETED only
the offer orchestration processor :1194 missing eligibility-request params throws MODULAR_PROCESSING_ERROR OP-1002
the offer orchestration processor :4176 empty modular price-info map throws OFFERS_MISSING OP-1000
the offer-data cache handler :266 cache hit returns stale the offer-package response, live offers never recomputed
```

## 2. the channel-market config matrix and feature-flag suppression

```text
the offer orchestration processor :716 SUPPRESS_ACCELERATED_OFFERS removes accelerate=true price-info rows
the offer orchestration processor :729 SUPPRESS_RELATIVE_AND_DELTA_PRICING disables delta/relative pricing
the offer orchestration processor :733 enableXMOffers=false when LOCATION_CAPS lacks MOBILE or IS_XM_SALES_ENABLED=false
the offer orchestration processor :1099 suppressMobilePlansForNextGen removes UNLIMITED-PREMIUM/BY_THE_GIG/UNLIMITED-PLUS when XM journey disabled
the offer orchestration processor :1303,1402 disableEpcMobileOffers strips MOBILE_CATALOG LOS
the offer constants :155 SUPPRESS_EXIST_SPDTIER, 207 SUPPRESS_RELATIVE_AND_DELTA_PRICING, 260 SUPPRESS_ACCELERATED_OFFERS
the eligible-offers utility :832 ENABLE_XM_JOURNEY_SELECTION=false keeps UNLIMITED_PLUS in suppress list
```

## 3. Content and metadata exclusion

```text
the offer orchestration processor :1017,2364 OFFERS_WITH_NO_CONTENT OP-1014 when finalContentMap empty
the offer utility :477 APPD_EXCLUDED=TRUE skips APPD, 490 MPD_EXCLUDED=TRUE skips MPD
the offer utility :507 generic ignoreOfferBasedOnMetadata TRUE excludes price-info rows
the offer utility :1337 cart MPD_EXCLUDED_LOBS characteristic drives per-LOB MPD skip
the eligible-offers utility :140 non-modular OfferReference never creates PriceInfo
the eligible-offers utility :171 no offerPriority plus not upsell logs Skipping offer, no price-info rows
the eligibility orchestration implementation :2355 SUPPRESS_OFFER_METADATA strips matching additionalMetadata
```

## 4. LOB, channel, location, and device filtering

```text
the eligible-offers utility :553 removeIf non-modular or LOB-mismatched groups
the eligible-offers utility :599 the rating service drops MOBILE_CATALOG lineOfService and BULK_ZERO offerType
the eligible-offers utility :674 filterOfferPriceInfoByLobs keeps only intersecting the enterprise catalog LOBs
the qualification helper :595 filterModularOffers keeps only modular==true when isModular
the qualification helper :596 filterXMOffersForProximity removes WIRELESS when isProximity
the offer-management response mapper :92 skips primaryIndicator==SECONDARY
the offer-management response mapper :93 isProximity plus presentAsHsd continue
the offer-management response mapper :110 non-modular drops UPSELL, supressXhs drops XHS LOBs
the eligibility orchestration implementation :1194 opportunity.isXhEligible==N sets supressXhs=true
the eligibility orchestration implementation :2286 proximitySearch or not planBuilder skips WIRELESS LOB
the shopping orchestration implementation :1946 isSuppressShoppingOffer or supressXhs nulls shoppingOffer
```

## 5. Transfer, bulk, MDU, and complex flows

```text
the shopping orchestration implementation :2258 forTransfer==true nulls shopping-offer references plus suggested groups, WARNING NO_OFFERS_FOR_TRANSFER
the shopping orchestration implementation :2250 isDigitalBulkFlow routes to filterShoppingOffersBasedOnProductRules, else filterBulkZeroAndUpsellOffers
the shopping orchestration implementation :2323 drops BULK_ZERO and BULK_REV_FEATURE types
the eligibility-query helper :146,197,202,223,229 MDU_OFR flag mismatch excludes basic and composite synthetics
the eligibility-query helper :410,416,425 downgrade-unsupported channel removes offers not in base_offer_upgrades_to or base_offer_downgrades_to
the offer DAO implementation :752 complexId null with mduAvailabilities present returns false
the offer DAO implementation :756 masterMdu mismatch returns false
the offer DAO implementation :763 contractId mismatch or included==false returns false
```

## 6. Customer, credit, fraud, and prepaid gates

```text
the eligibility-rule helper :585 credit-tier market rule removes LOS in excludedLinesOfService
the eligibility-rule helper :664 agent-threshold minimumPrice null or below totalMrc-threshold removes offer
the eligibility-query helper :1899 IS_FRAUD_LOCATION drops non-PREPAID, 1904 isPrepaidOfferEligible=false drops PREPAID on pending-disconnect or move
the offer-management response mapper :104 creditStatus!=GOOD plus creditCheckPassRequired plus empty tier continue
the rule-context builder :80 GCI getCustomerInfo null leaves AMC and LOCATION_CAPS unset, rules fail closed
the offer DAO implementation :1461,1237 eligibility customerStatus or customerType mismatch excludes
```

## 7. Oracle temporal, version, market, and channel predicates (base-offer-table family)

```text
the offer DAO implementation :1441 ov.state!=ACTIVE, 1444 ov.versionStatus!=COMPLETE, 1442 startDate>effectiveDate, 1443 endDate<effectiveDate
the offer DAO implementation :1445 ov.effectiveDate not max <=effectiveDate
the offer DAO implementation :1450 oa.state!=ACTIVE, 1453 oa.versionStatus!=COMPLETE, 1451 startDate>effectiveDate, 1452 endDate<effectiveDate
the offer DAO implementation :1448 oa.market not in marketHierarchy, 1449 not max market level
the offer DAO implementation :1454 channel not bound via the availability-channel binding table, null not allowed in native path 1213
the offer DAO implementation :1458 eligibility state!=ACTIVE, 1459 versionStatus!=COMPLETE, 1460 not max effectiveDate
the offer DAO implementation :1463 campaignCode present without matching campaigns.name
the offer DAO implementation :1468 bundle requested but bo.isBundle!=TRUE
the offer DAO implementation :1480 promotionalOffer flag mismatch, 1486 autoQualify==TRUE excluded
the offer DAO implementation :1488 intention acquisition/retention/winback mismatch
the offer DAO implementation :694 null or empty offerAvailabilities returns null, 699-702 non-ACTIVE or non-COMPLETE or not after effectiveDate skipped
the offer DAO implementation :714 no market hierarchy hit returns null
```

## 8. Eligibility, applicability, and visibility rules (the offer-management service)

```text
the eligibility-rule helper :229 MvOfferRule evaluate==false removes SERVICE_OFFER_NUMBER, UPSELL exempt
the eligibility-rule helper :235 AI ELIGIBILITY plus AI_RETENTION/AI_ACQUISITION both false removes
the eligibility-rule helper :309 ELF related rule false strips from relatedOfferNumbers
the eligibility-rule helper :556 applicable non-synthetic offer with minimumPrice==null stays so=false, removed
the eligibility-rule helper :563 global DELTA_MRC rule false removes
the eligibility-rule helper :906 MvTargetedRule false removes, 948 location-cap LOB mismatch removes
the applicability-rule helper :105 applicability MvOfferRule false removes, no UPSELL exemption
the visibility service helper :65 null GetAttributesResponse leaves V_* unset, visibility rules fail
the visibility service helper :94 missing V_LOB, 100 missing V_PACKAGE_*, 106 missing V_PRODUCT_TIER fail tier rules
the rule-context builder :95 getAttributes null leaves V_* unset, 148 partial RuleContext skipped, 183 unknown customerStatus drops CustomerStatus
the eligibility-query helper :2276 modular==true removes non-synthetic service offers, 292 SEASONAL diverted, 599 not in offer-list retrievalForUpgrade removed, 605 in excluded set removed
```

## 9. Presentation and pricing limits

```text
the offer orchestration processor :2042 PB2_OFFER_TIER_COUNT and PB2_CONTRACT_TIER_COUNT top-N filtering
the offer orchestration processor :3728 contract presentation limit removeIf, 3684 promo presentation limit removeIf
the offer orchestration processor :3775 isZeroContract plus isZeroPromo removes all PROMO plus CONTRACT PIs
the offer orchestration processor :4145 filterFlexiblePlans drops non-matching limited data plans
the offer orchestration processor :4162 suppressOtherBTGPlansForExistingBTGCustomer keeps only existing BTG option
```

## Triage order for production

```text
Check the offer-package service cache key sessionId+campaignCode, preload header, the eligibility engine shopping-offer list null, OFFERS_MISSING code
Check the channel-market config matrix SUPPRESS_* flags, disableEpcMobileOffers, XM journey, MPD/APPD excluded metadata
Check LOB intersection, channel binding, location caps, supressXhs, proximity WIRELESS removal
Check forTransfer, bulk versus MDU versus complexId versus masterMdu versus contractId
Check creditStatus, fraud location, prepaid eligibility, customerStatus and customerType
Check Oracle ST, VRSN_STAT, STRT_DT, EFCTV_DT, END_DT, max effectiveDate, market hierarchy level
Check the offer-management service MvOfferRule, ELF, DELTA_MRC, minimumPrice, agent-threshold, credit-tier LOS, V_* visibility context
```
