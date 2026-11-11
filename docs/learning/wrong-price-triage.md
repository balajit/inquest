# Wrong Price in offer-list retrieval — Fault Map and Triage Checklist

## 1. Cache staleness is first suspect

```text
the analyzed estate's offer orchestration processor :616,646,657 cached the offer-package response reuse on selectionsMatch or currentSelections hit
the offer-data cache handler :266 offer-list retrieval deserializes cached ResponseWrapper, corrupt payload yields wrong prices
the offer orchestration processor :714 getModularPrice stale ModularPricing seeds every downstream price
the eligible-offers processing handler :508 eligible-offers cache read bypasses the rating service plus APPD plus MPD refresh
the eligible-offers processing handler :1950 saveOfferPriceInfoToCacheAsync off-thread clone can be read before Mbps and bonus enrichment
Check: compare sessionId plus campaignCode cache payload timestamp versus live the eligibility engine timestamp, force live the eligibility engine via gatingType to isolate
```

## 2. Discount SQL and date-format fault

```text
the remote-data query DAO :136 remote-data discounts request selects PV.AMT monthlyCharges via LEFT JOIN PRICG_ELEM plus PROD plus PRIC plus PRIC_VAL
the remote-data query DAO :147 null PV.AMT from LEFT JOIN propagates null or zero discount
the remote-data query DAO :156 OA plus OV plus PV windows use TO_DATE(:effectiveDate,YYYY-MM-DD HH24:MI:SS)
the remote-data query DAO :200 binds with SimpleDateFormat yyyy-MM-dd hh:mm:ss 12h plus TODO Check if hh should be 24h, PM times mis-filter rows
the modular-shop DAO :703 uses TO_TIMESTAMP(:effectiveDate,YYYY-MM-DD HH:mi:ss AM), mixed formats across DAOs
the discount helper :143 getAPPD takes get(0).amount, wrong market or channel cache yields wrong autopay amount
the discount helper :58 exact LOB-list match required, extra or missing LOB suppresses valid MPD
Triage: log effectiveDate bind actually sent, run same SQL with HH24 versus hh:mi AM, compare PV.AMT rowcount
```

## 3. EDP override versus promo fallback

```text
the modular-shopping service implementation :243 aggregateOffers promoSummaries.length>1 decides promo versus EDP, single summary forces EDP path
the override-price handler :43 EDP-cache read with 15-min refresh can serve stale EDP, empty response cached as-is
the eligible-offers container :278 priceInfo.setType(EDP) in else branch, 354 populateSavings falls back to maxAmount equals monthlyCharges when offer-number-to-EDP-price map null
the eligible-offers processing handler :1685 sums overridePriceDetails amt per offerNumber, blank offerNumber skipped, null amt unguarded
the shopping service handler :60 blank OAuth returns null, same EDP miss fallback
Triage: check if type should be PROMO with savings>0 per the eligible-offers utility :1010, verify overridePriceDetails amt list for that offerNumber and market
```

## 4. APPD and MPD double-apply or skip

```text
the eligible-offers utility :417 monthlyCharges.subtract(appdAmount) for APPD-eligible, null APPD zeroes premium
the eligible-offers processing handler :802 addAppdBackToSeq1IfEligible subtracts APPD after composition, double call with the offer utility :2123 inflates discount
the offer utility :2123 applyAppd only to seq==1, multi-seq promos keep gross price
the offer utility :2109 applyAppdOnCompositeOffers skips ACPIE, misclassified offer wrongly bumped
the eligible-offers utility :338 MPD_EXCLUDED skips MPD, wrong metadata flips discount
the discount processor :104 monthlyCharges.add(discountAmt), sign error turns discount into surcharge
Triage: diff appdAmount and mpdDiscount inputs versus final monthlyCharges, check MPD_EXCLUDED and APPD_EXCLUDED metadata for that tier
```

## 5. Fees and taxes added twice or not at all

```text
the tax-fee helper :39 getFees returns null on exception, 58 getFeesByOffers null skips all video fees
the offer-data cache handler :104 populateTaxesAndFeesForVideoTiers mutates live maps before save, 133 empty-fees check skips refresh
the offer-data cache handler :156 composite fees copied via first-match pipe-split, wrong service-tier fee to bundle
the offer utility :394 updateFeesForPriceInfo adds feesTotal into monthlyCharges, called at the offer orchestration processor :1467,2810 double-adds BTV and RSN
the offer orchestration processor :2764 handleTaxesAndFees only updates tiers with empty fees, pre-populated wrong fees never refreshed
Triage: compare fees array per tier versus tax-service response for locationId plus newMarketRefId, check BTV_FEE_NAME and RSN merge in the content-mapping helper :287
```

## 6. Relative and deltaasi and existing-plan overwrite

```text
the offer orchestration processor :3089 updateRelativePricing early-returns for mobile, mobile tiles never adjusted
the offer utility :2214 isLobNotEligibleForRelativePricing excludes MOBILE plus HSD when suppressed
the offer utility :2337 getChargesToCompare uses only seq==1 charge, multi-seq compared on wrong leg
the offer orchestration processor :3208 MINUS change negates monthlyChargeDetails, stale change flag inverts delta sign
the offer orchestration processor :3340 relative loop overwrites tgtChargeDetails.monthlyCharges with deltaPrice, destroys absolute for reuse
the offer utility :1784 updateSequenceOnePriceWithExistingServicePrice overwrites seq1 with existing-service charge
Triage: disable relative and delta via suppress flag, compare base price-info rows versus relative price-info rows versus delta price-info rows for same tier
```

## 7. Content and promo nulling hides true price

```text
the content-mapping helper :228 COMPUTE_NO_CONTENT returns null, 271 computeContentValue null when fees or contentDataHolder null
the offer utility :2738 CONTENT_SERVICE_FAILED OP-1013 plus OFFERS_WITH_NO_CONTENT OP-1014 WARNING, offer flagged not presentable
the eligible-offers processing handler :1007 offer-content retrieval null market or channel or affiliate returns emptyMap
the discount processor :72 empty discountInfoMap leaves undiscounted base price
the plan-price handler :164 linePriceAfterPromotion equals linePrice minus promotionValue, missing promo match leaves gross as net
Triage: verify finalContentMap has entry for offerNumber, verify xmPromoInfoMap has promoBOID, verify the content service call status
```

## 8. Downstream silent nulls

```text
the pricing service handler :30 blank auth returns null, 33 catch returns null, mobile linePrice falls back to stale default
the shopping service handler :55 blank shopping token returns null, 74 override failure throws SHOPPING_SERVICE_ERROR
the modular-shopping handler :57 blank modular token throws AUTH_TOKEN_ERROR, 136 base-offer-by-type retrieval catch returns null
the recommendation data handler :35 null token returns null, 41 catch returns null, the recommendation services recommendations missing
the session service handler :72 getSalesConfigBySession catch returns empty list
Triage: check OAuth token issuance, REST timeout, Hystrix open, and whether fallback path was taken for that sessionId
```

## 9. Minimal triage order for one offerNumber

```text
1 Capture sessionId, offerNumber, newMarketRefId, channelName, effectiveDate actually sent to the remote-data service and the offer-management service
2 Compare cached the offer-package response versus live the eligibility engine shopping-offer references count for that offerNumber
3 Verify discount SQL PV.AMT row with HH24 bind, verify EDP override amt list, verify APPD and MPD amounts applied once
4 Verify fees array versus tax-service, verify BTV and RSN merge, verify no double add of feesTotal
5 Verify relative and delta versus base price-info rows with suppress flags off, verify seq1 versus multi-seq leg
6 Verify contentMap entry and promoBOID match, verify the content service status not FAILED
7 Verify downstream auth plus timeout plus fallback flags for pricing, shopping, modular, the recommendation service
```
