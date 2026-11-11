# Triage Problem Categories for offer-list retrieval Agent

## Loop1 — Symptom categories (what the agent must recognize)

```text
1. Empty offers map with HTTP 200 — the analyzed estate's offer orchestration processor :1154-1158 puts MESSAGES only when SHOPPING_OFFER_LIST null.
2. Hard OFFERS_MISSING OP-1000 — the offer orchestration processor :1162-1163, 4175-4176. Collapses all upstream filters to one code.
3. MODULAR_PROCESSING_ERROR OP-1002 — the offer orchestration processor :1194-1196. eligibility-request params empty, DocumentDB session miss.
4. Business divert — the offer orchestration processor :500-504 returns offer-by-line retrieval, skips eligible-offers processing.
5. PRELOAD_COMPLETED short-stop — the offer orchestration processor :1169-1176. Pricing, discount, content, tax never run.
6. Stale-cache reuse — the offer orchestration processor :616,646,657 plus the offer-data cache handler :266-286 readValue catch returns stale. Live the eligibility engine at 1146 skipped.
7. Wrong price discount branch — the offer utility :482,497 APPD_EXCLUDED / MPD_EXCLUDED, 2109-2123 seq==1 only. the discount processor :46 CONTENT_SERVICE_FAILED.
8. Wrong price fees and taxes — the offer utility :394 double-add at the offer orchestration processor :747,1467. the analyzed module:2764-2815 empty-only update.
9. Wrong price relative and delta — the offer orchestration processor :3089-3210 negate on MINUS, 3340 delta overwrites absolute. the offer utility :1784 seq1 overwrite.
10. No-content suppression — the offer utility :2738-2751 OP-1013 vs OP-1014. the content service contentMap null path.
11. Mobile and XM gate — the offer orchestration processor :733,1240,4668-4683 LOCATION_CAPS and IS_XM_SALES_ENABLED. 1099,2537 journey flag. 1303,1402 MOBILE_CATALOG strip.
12. the channel-market config matrix top-N silent drop — the offer orchestration processor :716,1253 SUPPRESS_ACCELERATED_OFFERS. 3728-3780 PB2 tier count plus promo limit.
13. Silent downstream null — the pricing service handler :30-35, the shopping service handler :47-55, the recommendation data handler :35-42, the session service handler :72 all return null or empty on catch. the offer-package resource helper :29-38 always 200 hides it.
14. Shopping transfer and bulk and suppress — the shopping orchestration implementation :2259-2266 transfer nulls refs. 2250-2255 digital-bulk fork. 1946-1949 suppressShoppingOffer nulls cart item.
15. Cart and cart translation worklist block — the shopping orchestration implementation :1259,1537,3421 cart-not-found. the submit-order implementation :2788 SS_CART_EMPTY_ORDER_TRANSLATION. 2412 isNeedsWorkList halts biller. the channel-management operation utility :3381,3415 cache miss to null.
```

## Loop2 — Cause categories (what the agent must distinguish)

```text
DATA — Oracle row fails ST, VRSN_STAT, window, market level, channel, eligibility.
Evidence: the offer DAO implementation :219-226 allOffersForChannelSQL, 383-416 allOffersForChannelMktSQL, 692-741 getEffectiveOfferAvailability, 864-879 getEffectiveOfferVersion, 780-825 hasEffectiveEligibility, 743-777 filteredForComplex. the base-offer entity :67,449,957 filters. the remote-data query DAO :156-183 discount SQL.
Differentiator: flashback base-offer, offer-version, offer-availability, and eligibility rows at effectiveDate. Row absent or ST not ACTIVE or VRSN_STAT not COMPLETE means DATA.

CONFIG — the channel-market config matrix Aff, Chn, Mkt plus SUPPRESS and ENABLE plus Drools globals flip same row.
Evidence: the channel-market config keys :5-59, the config-service REST proxy :75-92, the modular-shopping service implementation :205-211, the eligibility orchestration implementation :238-250,588-601, the criteria filter file:27-46, the offer rules file rules 7001-8001.
Differentiator: snapshot get-channel-market-configs incident vs golden. Flag flip without DB change means CONFIG.

RUNTIME — Cache hit plus async null GCI, AMC, V plus swallowed exception. Live would succeed.
Evidence: the shopping service cache :34-41 key newMarketId plus channel. the eligibility orchestration implementation :900-920,929-953 cache read and unmarshall. the cache key :29-200. the rule-context builder :75-114 catch to null. the customer-info callable :38-62, the rule-context customer-info callable :33-60, the visibility rule-context callable :24-26.
Differentiator: cache payload hash vs live the eligibility engine shopping-offer references. Force live via gatingType. Live returns means RUNTIME.

ENV — Inputs never reach predicate. Session, location, auth, timeout, hysteresis.
Evidence: the eligibility orchestration implementation :188-193 OPPORTUNITY_NOT_FOUND, 191 NEW_SESSION_REQUIRED, 905-907 catch returns null. the remote-data query DAO :40-43 empty guard, 64-66 catch to empty. the existing-customer helper :79-86 worklist default. Pricing and Shopping and the recommendation service handlers blank-auth to null.
Differentiator: require sessionId, trackingId, sourceSystemId, timestamp, newMarketRefId, channelName, effectiveDate. Same binds pass in lower env plus flashback row exists means ENV.

CODE — Predicate, format, mutation bug. Row plus config plus live all correct, code drops.
Evidence: the remote-data query DAO :200-221 hh vs HH24. the offer DAO implementation :699-702 after strict greater excludes equal. 724 clear destroys caller list. the base-offer entity :199-244 min price seq==1 only.
Differentiator: replay predicate isolated with incident binds. HH24 vs hh rowcount diff, after vs not-before boundary. Fix flips result with identical snapshot means CODE.
```

## Loop3 — Agent task categories (what the agent must do)

```text
1. Correlation — stitch POST /offers/retrieve to /sales/present-eligible to /modular/present to /present-eligible to /offer-management/query-eligible to /remote-data/run-query via x-tracking-id. Missing hop means propagation-break. Output trace lineage fact.
2. Cache validation — check Redis and S3 the offer-package response by sessionId plus campaignCode, the preload cache preload flags, cart translation order translation install or immediate outlets, hashCode vs prevDebtIdentifier. Output hit-stale, hit-valid, miss-forcedLive.
3. Count-drop walk — compare the eligibility engine shopping-offer references to the qualification service groups to offer lookup rows to price-info rows to respMap. First drop pinpoints service. No-drop with wrong amount goes to price path.
4. Predicate evaluation — parse offerAvailStatus, allOffersForChannelMktSQL, filterOffersByAvail into asserts ST equals ACTIVE, VRSN_STAT equals COMPLETE, window contains effectiveDate, EFCTV_DT equals max, market equals max-level winner, channel in chans. Fetch flashback rows. One fact per predicate.
5. Rule audit — eval order suppress flags, then EligibilityRuleHelper MvOfferRule, then DELTA_MRC and minimumPrice, then V_LOB and GCI null as provider fault, then OFFERS_WITH_NO_CONTENT. Price branch verifies HH24 bind, EDP override, APPD plus MPD once, fees no-double-add, relative suppress seq1, the content service not FAILED.
6. Replay — re-execute with frozen snapshot effectiveDate binds. Match to incident means temporal bug or catalog gap. Mismatch means config or code drift. Read-replica only, whyNotOffer and whyPrice endpoints, cache-diff side-by-side.
7. Escalation — first-match classifier: session null to service-wiring, cache-hit-stale to runtime-cache, the eligibility engine null plus messages to upstream-data, keysToBeRemoved to config, OFFERS_WITH_NO_CONTENT to content-data, Oracle predicate fail to catalog-data, OAuth null or timeout or breaker to runtime, market parent-miss to env. Persist lineage, emit remediation golden-diff, GCI-fix, bind-fix, cache-purge.
```

## Cross-loop matrix

```mermaid
graph TD
    S[Symptoms Loop1] --> C{ Cause Loop2 }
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

## Decision rule for new incidents

```text
If trackingId plus sessionId missing, emit trace confidence inferred with next_probe recorder and stop.
Always run cache validation before DAO work.
Always emit one fact per predicate with file colon line evidence and commit SHA.
Never collapse distinct drops to one code. Keep primary plus ranked alternates.
If confidence unknown, keep explicit unknowns plus next_probe flashback, RuleContext-dump, the channel-market config matrix-snapshot, the remote-data service-bind-log.
```
