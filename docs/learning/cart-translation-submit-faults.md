# Cart Translation for Submit Order — What Can Go Wrong

## 1. cart translation cache miss or corrupt cache forces live call or null

```text
the analyzed estate's submit-order implementation :2199 cart-translation cache read gated by ASYNC_TRANSLATE_SHOPPING_CART_ENABLED
the submit-order implementation :2201 null on miss, the blob utility.unmarshall failure, version mismatch, Couchbase vs DB miss forces live invoke cart translation with timeout risk
the channel-management operation utility :3381 cart-translation cache read catch swallows DB plus unmarshall plus ClassCast, returns null indistinguishable
the channel-management operation utility :3415 blob null or wrong type returns null, no error to caller
the channel-management operation utility :6016 clear cart-translation cache no-op on null sessionId or cartId, stale cart translation reused after cart edits
```

## 2. Null cart translation or null order translation blocks biller submit

```text
the submit-order implementation :1243 keep-session invoke cart translation catch only logs, cart-translation response stays null passed to syncSubmitOrder
the submit-order implementation :2788 null cart translation or null order translation creates SS_CART_EMPTY_ORDER_TRANSLATION worklist, needsWorkList true, no biller submit
the submit-order implementation :2562 null order translation or immediate-translation item group or ordered PPV items creates SS_CART_EMPTY_ORDER_TRANSLATION or SS_CART_EMPTY_PPV_ITEMS
the submit-order implementation :2381 cart translation ServiceRequest null yields null oosServiceRequest, submitOrder with null SR
the submit-order implementation :2412 isNeedsWorkList true halts biller submit with worklist message
```

## 3. Skip-translation and reschedule paths submit without translation

```text
the submit-order implementation :2194 restartAsIs plus reschedule plus seasonal-suspend plus inactive swap bypass invoke cart translation, downstream uses null cart translation
the submit-order implementation :2726 cart-translation response null plus ordTransTemp null passed to submitOrder for reschedule and cancel, biller submit without translation
the common order-service connector :215 createWorklistRequest accepts null order translation, builds Service array from cart only
```

## 4. Null cart, opportunity, location, and billingKey

```text
the channel-management operation utility :17004 cart.getId NPE on null cart, opportunity.getCustomerProfileRef NPE
the channel-management operation utility :17004 locationId plus proximityLocationId both null leaves tscRequest.locationId unset, ShoppingService validation error
the channel-management operation utility :17016 billingKey null from custMoveInfo or opportunity accountNumber propagates to TSR market resolution
the cart-conversion implementation :47 null request returns empty response silently, 49 null channel plus affiliate plus depts NPE
the cart-conversion utility :35 hardcoded null locationId causes market mismatch
```

## 5. TranslateAccount to cart conversion drops lines

```text
the cart-conversion implementation :50 translateAccount null or throw uncaught, 52 taResponse null deref on locationGenesisCaps and orderId
the account-translation helper :322 lobTranslationItems.put los null on empty translationItems, downstream addAll NPE
the account-translation helper :337 code.hashCode key collision plus instability causes billingCode to tier mismatch
the account-translation helper :394 null ActionType falls through, missing active plus pendingAdd plus remove ChargeDetails
the account-translation helper :488 catch swallowed, feature-only packages missing with no log
the cart-conversion helper :50 tierId null returns null charges, 52 addAll on null entry NPE
the cart-item conversion helper :49 null package item returns null cart name
```

## 6. Pseudo-TSR to TSR transform drops products and sequences

```text
the cart-translation builder :727 shoppingCart null returns null, submitOrder null defaults true causing unintended submit
the cart-translation builder :832 billingKey null falls to new-customer branch for existing customer, wrong pseudoSR path
the cart-translation builder :989 malformed lob equals product string causes ArrayIndexOutOfBounds
the offer-management request builder :435 pseudoTSR SystemException maps to ERROR_ACCESS_OFM, generic maps to ERROR_FROM_OFM
the offer-management request builder :413 non-numeric productNumbers pass to pseudoTSR, findProductByNumber empty yields null product
the translation request builder :587 pseudoSr null returns null, empty serviceItemGroups still calls TSR yielding empty TSR
the translation request builder :611 null productNumber skipped, missing productType map misclassifies service as feature
the translation request builder :740 null orderItemAction drops whole device services, 851 null featureLOB attaches cross-LOB
```

## 7. the service-request translator null market plus product plus price

```text
the service-request translator :308 market null returns empty TranslationResponse with no legacyItemGroups, caller sees success with no codes
the service-request translator :340 effectiveDate null defaults to now, null customerProfile NPE on creditProfileType
the service-request translator :406 findProduct null on missing productNumber, null billingCode productId yields null productNumber in LegacyCode
the service-request translator :575 findPriceValue null leaves amount null in LegacyCode
the service-request translator :586 discountCodes null for-each NPE, empty billingCodeAmounts leaves codeAmount null causing subtract and divide NPE at 912
the service-request translator :1492 null activity adds to both add and remove sets, duplicate billingCode pending mismatch
```

## 8. Downstream null propagation and worklists

```text
the submit-order implementation :3202 order translation null passed to createWorklistRequest plus TLK plus WQM
the submit-order implementation :3231 getInstallationDetails.getActivationDate deref NPE on null order translation
the submit-order implementation :2309 HdTech negotiatedAmount plus applyToDeviceIds null must be guarded or charge skipped
the common order-service connector :988 campaigns[0] NPE swallowed leaving empty customerOfferID
the common order-service connector :242 workLists null addAll NPE, caught as generic Exception then FATAL_ERROR
the common order-service connector :803 response null isSuccess NPE, 1056 NullPointerException masked as fallout without field name
```
