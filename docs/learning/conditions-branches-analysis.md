# Conditions and Branches — Beyond the If List

## 1. What was missing

Previous reports listed conditionals as single lines like `filterBulkZeroAndUpsellOffers` or `SUPPRESS_ACCELERATED_OFFERS`. That names the `if` but hides the boolean expression and the `else` path. Production bugs live in the expression combinations and the untaken branch. Example: `if (!force-live-eligibility call && !selectionsMatch)` has four truth combinations but only one was traced.

## 2. How to read a branch fully

For each decision point record three parts. This is the fact shape the LLM needs.

```json
{"decision": "the analyzed estate's offer orchestration processor :637 use cached offers", "condition": "!force-live-eligibility call && !selectionsMatch", "true_branch": "lookup cart currentSelections then Redis offer-list retrieval(opiKey)", "false_branch": "skip cart lookup, fall through to live the eligibility engine at 1146", "fault_if_wrong": "stale cart selections reused when force flag mis-set"}
```

## 3. Worked branch tables from this codebase

### 3.1 the offer-package service cache versus live the eligibility engine

```text
File: the offer orchestration processor :591 condition: !force-live-eligibility call(false) && isNotBlank(gatingType)
True: force-live-eligibility call=true, skips cache at 595-658, forces live the channel-management service call at 1146
False: honors cache, may return stale the offer-package response at 616,646,657
Combinations: force=true bypasses all cache; force=false plus gating present still forces live; force=false plus gating blank allows cache
Missed branch: gatingType set by CA_LL_APPROVED at the channel-management service helper :96 forces live even when cart unchanged
```

```text
File: the offer orchestration processor :637 condition: !force-live-eligibility call && !selectionsMatch
True plus currentSelections non-empty: Redis offer-list retrieval(opiKeyBuilder with selections) at 646
True plus currentSelections empty: Redis offer-list retrieval(sessionId+campaignCode) at 657
False: skips both lookups, goes live
Missed branch: campaignCode appended to key at 643,654 — same cart with different campaign misses cache and rebuilds prices
```

### 3.2 the channel-management service shop-by-IP versus BAU

```text
File: the eligibility orchestration implementation :188 condition: tpkeSession==null || opportunity==null
True: throw OPPORTUNITY_NOT_FOUND, no the eligibility engine, the offer-package service gets OFFERS_MISSING at 1163
False: continues to isCppMaskedSession at 191, then shopByIPAddress check at 202-206 requiring all of tpkeSession plus affiliateProfile plus shopByIpEnabled plus marketId
True of 202-206: shop-by-IP path with VAP fallback, peoRequest marketId ignored
False: BAU path requiring opportunity plus locationRef plus market hierarchy
Missed branch: opportunity exists but affiliateProfile.shopByIPAddressEnabled null falls to BAU and then fails marketId null downstream
```

### 3.3 Modular versus bulk versus EBI routing

```text
File: the shopping orchestration implementation :2250 condition: isDigitalBulkFlow(req) where CONNECTED_BUILDING LOCATION_TYPE equals BULK
True: filterShoppingOffersBasedOnProductRules, keeps BULK_ZERO plus VIDEO BULK_REV_FEATURE only if OFFER_PRODUCTS subset of QEP eligibleProducts
False: filterBulkZeroAndUpsellOffers, drops all BULK_ZERO plus BULK_REV_FEATURE
Missed branch: digital-bulk request with missing OFFER_PRODUCTS metadata at 2393 falls to valid default and keeps bulk offers that should have been filtered
File: the eligibility orchestration implementation :649 condition: ebiRanking true plus accountNumber non-blank plus shopping-offer list length>0
True: EBI ranking overwrites order, wrong EBI response reorders Service offers without code
False: preserves the qualification service order, hides EBI outage as ranking miss not failure
```

### 3.4 DAO Criteria versus native SQL channel handling

```text
File: the offer DAO implementation :1454 Criteria LEFT_JOIN oac: condition oac.id==channelId OR oac.id IS NULL passes, else fails
True plus null: avail bound to no channel still passes in Criteria path
False: avail bound only to other channel fails
Native path OFFER_BY_AVAILABILITY_ELIGIBILITY 1213: condition CHANS_ID IN (channelId, ALL_CHANNELS), null fails because no IN match
Same offer passes Criteria but fails native depending on which finder ran: offer lookup Criteria vs offer lookupForNonMduOrMdu native
Missed branch: ALL_CHANNELS row passes both, single-channel row diverges — explains why offer appears in one flow but not another
```

### 3.5 Eligibility market-level max versus date max

```text
File: the offer DAO implementation :1449 condition: oam.level equals max(level where oa2 in hierarchy and efctv<=date and COMPLETE)
True plus 1456 efctv equals max at winning level: avail kept
False of either: avail dropped even if ACTIVE and in-window, because deeper market level shadows parent
Combinations: ACTIVE true plus COMPLETE true plus in-window true plus max-level false still drops — triage checking only ST and dates misses it
Same pattern for eligibility at 787-820: market intersection non-empty plus level>=current plus latest efctv at winning level all required
```

### 3.6 Submit cart translation cache versus live versus skip

```text
File: the submit-order implementation :2194 condition: restartAsIs plus reschedule plus seasonal-suspend plus inactive-swap plus message!=null
True: bypasses invoke cart translation entirely, downstream uses null cart translation, biller submit without translation
False: 2199 cache read gated by ASYNC_TRANSLATE_SHOPPING_CART_ENABLED, 2201 null on miss plus unmarshall fail plus version mismatch forces live call
Live fail at the channel-management operation utility :17088: timeout or allowCommercialAccount false throws, caught at 1243 as log-only in keep-session path leaving null cart translation silently
Missed branch: TAX plus FEE cached cart translation from validateAndReviewCart with submitOrder=false reused for submitOrder=true at 17088 flag mismatch, totals wrong with no error
```

## 4. Pattern to generate branch facts automatically

```text
For each if plus else-if plus else in changed files, emit one fact with exact source text of condition,
normalized AND-OR tree, true file:line range, false file:line range, and state mutated in each range
For each && chain, emit combination table with 2^n rows marking which row leads to stale cache, live call, silent null, or worklist
Link DAO predicates to live row values: ST, VRSN_STAT, STRT_DT, EFCTV_DT, END_DT, market level, channel binding, custStat, custType
Link rule predicates to RuleContext keys: V_LOB, V_PACKAGE_*, V_PRODUCT_TIER, GCI AMC_*, LOCATION_CAPS, minimumPrice, DELTA_MRC
The LLM then answers which combination held for a sessionId instead of re-reading 5000-line orchestrators
```
