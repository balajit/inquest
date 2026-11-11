# Production Triage Runbook — offer-list retrieval Wrong or Missing Offer

## 1. Required incident keys

```text
Collect before any lookup: sessionId, trackingId, sourceSystemId, sourceServerId, timestamp,
offerNumber in question, newMarketRefId, channelName, customerStatus, customerType, effectiveDate sent to the analyzed estate's remote-data service and the offer-management service
Without trackingId plus sessionId, the offer-package service to the channel-management service to modular to shopping to the offer-management service to the remote-data service hops cannot be joined
```

## 2. Current triage flow when running

```mermaid
graph TD
    A[Alert: missing or wrong price] --> B[Correlate by trackingId+sessionId in Kibana/CloudWatch]
    B --> C[Compare the offer-package service request vs response logs the offer-package entry resource :103 vs 112]
    C --> D{Cache hit? Check Redis S3 the offer-package response by sessionId+campaignCode}
    D -- Yes --> E[Force live the eligibility engine via gatingType, diff cached vs live]
    D -- No --> F[Walk counts: the eligibility engine shopping-offer references to the qualification service groups to offer lookup rows to price-info rows to respMap]
    F --> G[Check the channel-market config matrix snapshot vs golden for SUPPRESS_* and MPD/APPD excludes]
    G --> H[Re-run the remote-data service runquery with incident effectiveDate binds, check ST/VRSN_STAT/windows/market/channel]
    H --> I[Check RuleContext V_* plus GCI plus Drools fired rules]
    I --> J[Classify: service vs data vs config vs runtime vs env]
```

```text
Logs: the offer-package service Quarkus Logback JSON to Kinesis Firehose to Kibana CloudWatch,
modular plus the channel-management service plus shopping plus the offer-management service Spring Logback to Kafka concise plus verbose topics
Metrics: offer-list retrieval_count plus offer-list retrieval_time per ECS task, ALB plus Redis plus S3 latency in CloudWatch
Caches: Redis two-node plus S3 s3.persistence.enabled.for.offer, hidden POST refresh endpoints for national and content caches
Chain: POST /offers/retrieve to POST /sales/present-eligible to POST /modular/present
to POST /present-eligible to POST /offer-management/query-eligible to POST /remote-data/run-query
Configs: application-feature.properties LOB weights plus PB2 counts, the channel-market config matrix channel-market configs per affiliate channel market,
enterprise-catalog.shopping.* plus the enterprise catalog.offer-management.* flags via Spring Cloud Config, stage profiles pseudo-dev preprod prod
Data: the base-offer table plus the version table max-EFCTV_DT plus the availability table winning market level plus elig winning row, flashback to incident time not sysdate
```

## 3. What to check per symptom

```text
Missing Service offer: verify the eligibility engine shopping-offer list null with messages, then the channel-market config matrix SUPPRESS plus MPD/APPD excludes,
then LOB intersection plus channel binding plus locationCaps, then forTransfer plus bulk plus MDU plus complex,
then customerStatus plus Type plus credit plus fraud, then Oracle ST plus VRSN_STAT plus windows plus hierarchy,
then MvOfferRule plus ELF plus DELTA_MRC plus minimumPrice plus V_* visibility
Wrong price: compare cached vs live payload timestamp, verify discount SQL PV.AMT row with HH24 bind,
verify EDP override amt list vs promo fallback, verify APPD plus MPD applied once with correct metadata,
verify fees array vs tax-service and no double add of feesTotal, verify relative plus delta with suppress off on seq1 leg,
verify contentMap entry and promoBOID match with the content service not FAILED, verify OAuth plus timeout fallbacks
```

## 4. Further helpers to build

```text
TrackingId lineage store: per-hop in plus out counts with queryId and offerNumbers, first drop pinpoints service
Incident snapshot bundle: one click captures the eligibility engine JSON, the channel-market config matrix snapshot, RuleContext V_* plus GCI,
the remote-data service binds with rowcounts, Redis payload hash, Drools fired rules, Oracle flashback rows for effectiveDate
Live explain endpoints: whyNotOffer?offerNumber=&sessionId= returns predicate or rule or config with file:line,
whyPrice?offerNumber= returns base plus APPD plus MPD plus fees plus EDP vs promo math with inputs
Effective-date replay: re-execute the offer DAO implementation predicates and discount SQL with historical binds,
distinguishes HH vs HH24 date bugs from catalog gaps
Cache diff view: side-by-side cached vs live the offer-package response with monthlyCharges plus fees plus promotions plus contentMap deltas
Rule audit listener: log every MvOfferRule plus DELTA_MRC plus visibility evaluation with inputs and result,
missing V_LOB or GCI appears as context-provider fault not silent exclusion
Related docs: investigation-platform-blueprint.md for triage classifier, llm-fact-platform-design.md for fact schemas,
service-offer-not-presented-reasons.md plus supplement for full exclusion list, wrong-price-triage.md for price faults,
primary-pickup-correction.md for full seven-hop chain to the base-offer entity
```
