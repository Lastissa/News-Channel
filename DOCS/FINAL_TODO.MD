# REMAINING PHASE

## ADS MNGT 

## SERVICES MNGT

# REASON FOR ORDER OF OPERATION

First focus is on the ads mngt because its faster and easier to finish since there is already a scope available for it

# ADS MNGT - FULL
## TODO:
### Advertiser onboarding
In the /promote-your-bussiness/-> the page open a welcome with benefits of advertising with abureport and quick ux of "ready to promote your bussiness? create account to view up to date analytics and data about your adverts"

"advertise their product at just 255 Naira "

#### prices ordering
* **REGULAR:** create adverts that user see and place the banner on our news channel = 255 naira weekly
* **PRO:** regular + have a dedicated single page website build for your bussiness + analytics dashboard to track clicks, views, traffic coming from abureport itself, traffick coming from other clickes(differentiatable because by default abureport send utm_source to all its advert)= 500 naira weekly
* **ADVANCE:** premium user interface + multipage(sub path e.g /about/ etc , all custom) and desing for hooking user to your products (NB: WE CANNOT GURANTEE USER PURCHASING YOUR PRODUCT AT THE END BUT WE WILL TRY TO HOOK THEM) = 1000 weekly + free personalized domain + free SEO handling + all benefit from **PRO** = 1000

this plans are shown in the partner-with-us page/ alongisde the image(advertise with us image)

Special Launch promo: as we just launch - we are offering advance plan for just 500 , tap to get your discount (the tap already holds a message where advertiser send a prefilled whatsapp dm to contact support number and then the whatsap contact can generate a real refrence id for them ), **REFRENCE ID IS A CRYTOGRAPHIC SIGNATURE USED THAT IS USED AS THE PRYMARY KEY TO ACCESS THE ROW CARRYING DATE_CREATED, PLAN_NAME, ADVERTISER_ID(foreign key to auth - an extra feild is_advertiser boolean)**


----
* For The advance -  
---

---
**implementing paystack was rigid so swithcing to a more secure mean of payment** -> generate a refrence id at point of payment and the amount to pay based on what the potential advertiser have select from our advertising plan(all the )
* dedicated 

### Advertiser dashboard
- [x] Advertiser sign-up at `/auth/advertise/signup/`, tagged with `Auth.is_advertiser`.
- [x] Advertiser dashboard at `/advertise/dashboard/` showing real advert enquiries and an honest empty state for click/view performance.
- [x] Advertiser profiles default to the dashboard, with links back to the reader profile.
- [x] Issue one `AdvertReference` per advert. It is permanent, stored plaintext, and linked to an existing `Auth` account selected by email. Keep the plan expiry as a separate field.
- [x] Reference format: 16 characters = first 5 letters of the account email + `DDMMYY` + 5 random characters. Enforce uniqueness and show it only to the owner and ads staff.
- [x] Add reference issuance to the staff flow after payment is confirmed. Do not create duplicate references when the same email buys another advert; issue a new reference for each advert, not each account.
- [x] Require a signed-in account that owns the reference before showing analytics or advert controls. Registration logs users in without email verification, so the owner check must not rely on the email being verified.
- [x] Add `Auth.is_ads_staff`. Make it selectable on Create Staff and editable on staff detail, and use it to grant ads/PANEL access without granting full superuser rights.
- [x] Track advert clicks and views. On-site links should carry `utm_source=abureport`; classify external traffic separately so the dashboard can show on-site vs external performance.
- [x] Add advert lifecycle fields (status, start/end dates, plan, public page URL) and a staff view for pausing, renewing, and replacing an advert.
- [x] Keep `/ads/` staff-built on our domain. If raw HTML remains in use, validate or sanitise it before render and keep CSP report suppression scoped to `/ads/` only.
- [x] Keep the Home advert rail reader-driven: add autoplay, no numeric counter, and always horizontally scrollable.
- [x] Add a 32-second click-to-play advert preview to the promote page, with a local poster, native controls, and no autoplay.
- [x] Serve the promote flow from `ads.<domain>/` and 301 the old `/promote-your-bussiness/` URLs there, with ads-host canonical/social URLs and news-site links returning to the main domain.
- [x] Show `AdvertReference.subdomain` in Django admin list/search for ads staff review.

The ads desk lives at `/control/ads/` (admin, superuser or `Auth.is_ads_staff`). Tracking routes live under `/ads/view/<reference>/` and `/ads/click/<reference>/`; paused or expired references stop showing in the home rail and stop sending readers to the advertiser. Views are deduplicated per session/IP for an hour and clicks for five seconds, and raw IPs are never stored.

The public page is served from `https://ads.<domain>/` when `ADS_HOST` is set, or derived from the first public `ALLOWED_HOSTS` entry in production. Local, ngrok and test hosts keep the path until `ADS_HOST` is set explicitly. DNS and TLS for the ads subdomain still need to be added at the domain/hosting provider before the production host can resolve.

Follow-ups: targeted subdomain/ads-host/desk tests and any remaining advertiser analytics/dashboard gaps should be added or updated as the ads product scope is finalized.

### Analytics for advertiser




---
# MERGING OTHER MD FOR SERVICE HERE 
# ABUREPORT SERVICES: ARCHITECTURE AND IMPLEMENTATION DOCUMENT

Status: Proposed architecture

Owner: Abureport product team.

Last reviewed: 2 December 2026.


**Decisions already taken for this document:**

- Primary fulfilment API: VTPass.
- Primary collection gateway: Monnify.
- Service app location: `SERVICES/` **Not to be confused with `service.py ` or `internal_services`.

This document is the contract for the next implementation pass. It describes what to build, which endpoints to call, where the trust boundary sits, what must never be trusted from the browser, and how the purchase becomes automatic without a human in the loop.
**It also will describe how to easily migrate from one 3rd services e.g one payment gateway, the 3rd party that delivers our services we render.**

---

## 1. Feature Introduction

Abureport already publishes news, archives, profiles and adverts. SERVICES adds a small storefront for education products sold to Nigerians. A visitor opens `/services/`, sees a grid of products, opens a product page, pays, and receives the digital product without contacting staff.

**The word automatic in this context has a narrow meaning:**

> The server does the verification, the release of tokens, etc, its only when support is needed by user does dedicated staff for advert (control by additional feild in staffprofile / auth ) step in to help

The browser can only start the process and observe progress. The server is the only source of truth for price, payment status, fulfilment status and delivered value.

---

## 2. MVP scope

### 2.1 Included in the MVP

| Product | Internal name | Customer facing name | Upstream serviceID |
| --- | --- | --- | --- |
| WAEC result checker e-PIN | `waec_token` | WAEC Token | `waec` |
| JAMB registration e-PIN | `jamb_epin` | JAMB EPIN | `jamb` |
| WAEC private candidate registration PIN | `waec_registration` | WAEC Registration | `waec-registration` |
| Neco Result Checker | `waec_token` | NECO token | `neco` |


### 2.2 Explicitly out of scope for the MVP

* NABTEB and NBAIS PINs,
* JAMB Direct Entry and mock-only PINs,
* bulk school epin purchases,
* WAEC ORIGINAL CERITIFATE 
* result checking on the user's behalf, past-question APIs, CBT practice, tutoring, scholarships, university admissions, subscriptions, wallets customers can top up, and any staff-operated manual fulfilment screen beyond exception handling. Section 15 lists these as later work.

### MANUAL SERVICES
Some of the `OUT OF THE SCOPE` will be manual and for now i cannot really decide but before implementation, they will be decided

### 2.3 Success criteria for the MVP

- [ ] `/services/` renders a responsive grid with at least two cards per row on a phone.
- [ ] Filters work by exam body, product type and availability.
- [ ] Each product has its own page at `/services/<slug>/`.
- [ ] A buyer can pay with card or bank transfer through Monnify and receive the PIN without staff action.
- [ ] A duplicate webhook, a browser refresh, or a closed tab cannot create two purchases or release a PIN twice.
- [ ] Price shown to the buyer, price charged, and price paid to VTPass are reconciled against stored records.
* [ ] An attached task to the health/ perform the "check current price on vtpass and check it against what we have in the db, if they are the same, nothing happens, if jot, i get a mail sent to `lastissa11@gmail.con`"
---

## 3. App Location
Under the `services/` path 

wILLL Register both slash and no-slash variants for the two webhook routes, because Django's `APPEND_SLASH` redirect on a POST can drop the request body. Both views will use `csrf_exempt` and verify provider signatures or re-query before doing anything.

### 3.4 Navigation

Add Services as a permanent top-level link immediately after News category and before the authenticated-only group:

Fit rules:

- Keep the label `Services`, not `Our Services` or `Digital Products`.
- On desktop widths above 1280px the row keeps nine items with the existing gap.

---

## 4. Architecture at a glance

```text
Browser                 Abureport Django                 External systems
-------                 ----------------                 ----------------
GET /services/    -->    SERVICES catalogue  <--> cache/DB
GET /services/waec-token/
                  -->    price snapshot from DB

POST checkout     -->    create ServiceOrder (PENDING_PAYMENT)
                  -->    Monnify init-transaction
                  <--    checkoutUrl
browser pays      -------------------------------------> Monnify hosted checkout

Monnify webhook   ----->  /services/webhooks/monnify/
                          verify HMAC signature
                          verify transaction by reference
                          amount and status checked
                          order -> PAID_PENDING_FULFILMENT

                  -->    VTPass /api/pay with stored request_id
                  <--    code 000, status pending or delivered
VTPass webhook    ----->  /services/webhooks/vtpass/
                          never trusted alone, always /api/requery

                  -->    store PIN encrypted
                  -->    release to buyer page + Resend email + optional SMS
                          order -> DELIVERED

reconciler        -->    pending requery, wallet balance, price drift, refunds
```

Only two external calls are on the money path: Monnify for payment truth and VTPass for product truth. Everything else is notification or communication.

---

## 5. Data model

All amounts are integers in kobo. Will Never store money as a floa and convert to naira only at the API boundary where Monnify expects it.

### 5.1 `ServiceCategory`

- `name`, `slug` unique, `description`, `is_active`, `sort_order`.
- MVP rows: `examination-bodies` or one row per body if filtering by body needs to be data driven.

### 5.2 `ServiceProduct`

- `category` FK, `slug` unique, `name`, `summary`, `description`, `how_it_works` text.
- `service_id` string, for example `waec`.
- `variation_code` string, nullable for products whose variation is chosen at purchase time.
- `requires_profile_code` boolean, true only for JAMB.
- `requires_phone` boolean, true for all three MVP products because VTPass requires `phone`.
- `is_active`, `sort_order`, `created_at`, `updated_at`.
- `meta_title`, `meta_description` for the existing SEO patterns.

Never store a hardcoded price on this row. Prices come from `ServicePriceSnapshot`.

### 5.3 `ServicePriceSnapshot`

- `product` FK, `variation_code`, `variation_name`.
- `unit_price_kobo`, `convenience_fee_kobo`, `commission_kobo` expected from VTPass(understanding of this model here gone: `TODO`).
- `customer_price_kobo`, the amount charged through Monnify.
- `source` choice `vtpass_api` or `manual_review`.
- `fetched_at`, `valid_from`, `valid_until`, `is_active`.
- Unique constraint on `(product, variation_code, fetched_at)` is not needed. Instead i will use `(product, variation_code, is_active)` where possible or select the latest row by `fetched_at` for duplicate testing.

Rule: the price snapshot attached to an order is immutable. If VTPass changes the price after checkout starts, the server stops new purchases of that variation and alerts staff(the staff to alert are all admins only). It does not silently reprices a live order.

### 5.4 `ServiceOrder`

- `reference` unique, generated in Python with a secure crypographic, short, uppercase, not sequential.
- `buyer` FK to `AUTHENTICATION.Auth`, nullable only if guest checkout is later approved. MVP requires sign-in(a gentle `for secured transaction + maximum customer support, please sign in`)
.
- `product` FK, `price_snapshot` FK.
- `quantity`, fixed at `1` for MVP.
- `amount_kobo` copied from the snapshot.
- `status` choices: `PENDING_PAYMENT`, `PAID_PENDING_FULFILMENT`, `FULFILLING`, `DELIVERED`, `PAYMENT_FAILED`,`FUFILMENT_FAILED`, `PENDING_REFUND_BUSSINESS_CAPITAL_NOT_ENOUGH`,`REFUND_PENDING`, `REFUNDED`, `CANCELLED`.
- `phone`, `profile_code`, `candidate_name` only where required. Keep these fields minimal.
- `idempotency_key` unique, used on Monnify init and VTPass purchase.
- `created_at`, `updated_at`, `paid_at`, `delivered_at`.
- Index `(buyer, created_at)` and `(status, created_at)`.

tO AVOID LOSS OF PINS / TOKENS GOTTEN FROM VTPASS INCASE MONEY WAS SUCCESSFULL BUT DELIVERY WAS NOT(MAYBE DUE TO USER REFRESHING THE PAGE OR SOMETHING)

### SERVICE USER PROFILE
Just like how ads user have a different log in page, there is also a different log in page for service users and for better and faster uiux, the profile links should be visible in the service page so they can know if anything goes wrong, they know where to vuew all their transaction, response and code/tokens they bought.

### 5.5 `PaymentAttempt`

- `order` FK, `payment_reference` unique, `transaction_reference` nullable and unique when present.
- `gateway` choice, fixed to `monnify` in MVP.
- `amount_kobo`, `status`, `checkout_url` short lived, `raw_webhook` JSONField for audit with PIN fields stripped.
- `created_at`, `updated_at`.

One order may have several attempts. A failed or abandoned attempt does not destroy the order. The buyer can retry from the order page.

### 5.6 `FulfilmentAttempt`

- `order` FK, `vtpass_request_id` unique.
- `variation_code`, `amount_kobo`, `status` choices `INITIATED`, `PENDING`, `DELIVERED`, `REVERSED`, `FAILED`.
- `vtpass_transaction_id`, `purchased_code` ciphertext, `pin_ciphertext`, `serial_ciphertext`.
- `raw_response` JSONField with sensitive fields removed.
- `attempted_at`, `resolved_at`.

### 5.7 `WebhookEvent`

- `provider` choice `monnify` or `vtpass`.
- `event_id` or signature hash, `dedupe_key` unique.
- `payload_hash`, `received_at`, `processing_state`, `error`.

The unique `dedupe_key` is what makes duplicate webhooks harmless. For Monnify use `transactionReference` plus event type. For VTPass use `requestId` plus inner status plus `transactionId`.


<!--
I ONLY COMMENT IT OUT COS I DO NOT WANT HIS TO BE REVEALED OUT, I STILL WANT TO BE READING IT BUT IT SHOULD NOT BE EASILY VISIBLE


### 5.8 PIN storage

A delivered PIN is a secret. Must never be stored in plaintext or put in  `raw_response`, logs, emails sent to staff, analytics events or cache.

Use the `cryptography` package with a Fernet key from the environment:


```text
SERVICES_PIN_ENCRYPTION_KEY=<fernet key>
```

Store ciphertext in text fields. Decrypt only on the buyer's own order page, after authentication, and in the email body sent to that buyer. Log that a PIN was revealed, never the PIN itself. If the key is lost the PINs are unrecoverable, so back it up with the same care as `DJANGO_SECRET`.

-->
---

## 6. Money and pricing rules

1. Monnify shows the customer `customer_price_kobo / 100` as a naira amount. The server creates `ServicePriceSnapshot` from VTPass variation data plus an explicit margin decided by the product team.
2. The browser never posts a price. The checkout view reads the order row from the database.
3. The webhook handler checks `paymentStatus == "PAID"` and `amountPaid >= amount_kobo / 100`. A paid status with a different amount is treated as a mismatch and goes to `REFUND_PENDING`wuith instant mail sent to admins, not fulfilment.
4. Commission from VTPass is recorded but not spent. It is a wallet credit for Abureport, not a discount to show to the buyer.
5. VTPass prices move. The variation catalogue is refreshed every 15 minutes through `cache_or_run` and on the `variations-code-update` webhook. If the variation disappears or its price changes by more than an agreed threshold, disable the product automatically and alert staff.
6. I will prefund the system with some money that can surive up to 2 days worth of purchase and incase we have more than enough purchase where the moeny cannot be 
Published VTPass commission example for WAEC Result Checker PIN is ₦250 on the API channel, while their sandbox example response shows `unit_price` ₦900, `commission` ₦100 and `total_amount` ₦800. These numbers are illustrative and old. Treat the live variation response and your contracted rate as authoritative.

---

## 7. The automatic purchase flow in detail

### 7.1 States

```text
PENDING_PAYMENT
   |  Monnify webhook verified, transaction verified, amount matched
   v
PAID_PENDING_FULFILMENT
   |  server creates VTPass request_id and calls /api/pay
   v
FULFILLING
   |  code XXX + delivered, or requery delivered, or webhook + requery delivered
   v
DELIVERED

FULFILLING -> FAILED          
FULFILLING -> REFUND_PENDING    on reversed, timeout with no delivery, or wrong amount
PAID_PENDING_FULFILMENT -> REFUND_PENDING on repeated upstream outage
```

Every transition is a database transaction with `select_for_update()` on the order row. A transition is only written once. If a webhook arrives after the order is `DELIVERED`, the handler records the webhook event and returns success without touching the PIN.

### 7.2 Sequence

1. Buyer opens `/services/waec-token/`. Server reads the active `ServicePriceSnapshot` and renders the price. Nothing about the price comes from the request body or JavaScript state.
2. Buyer submits the form. For JAMB the form requires a profile code. For all three products it requires a phone number in Nigerian format.
3. `ServiceCheckoutView` validates input server side, creates `ServiceOrder` with `PENDING_PAYMENT` and a unique `payment_reference`, and calls Monnify `init-transaction`.
4. Server stores `checkoutUrl` in `PaymentAttempt` and redirects the buyer to Monnify hosted checkout. Card numbers never touch this application.
5. Buyer pays on Monnify. The `onComplete` callback and redirect only return the buyer to `/services/payment/return/`. That page says payment is being confirmed and shows the order status. It never marks an order paid.
6. Monnify POSTs `SUCCESSFUL_TRANSACTION` to `/services/webhooks/monnify/`.
7. Webhook view verifies the `monnify-signature` header with HMAC-SHA512 over the raw request body, using `hmac.compare_digest`. It writes a `WebhookEvent` with the unique `dedupe_key`, then returns `{"detail": "ok"}` with status 200 immediately. Slow work happens after the response through `transaction.on_commit` and a synchronous helper in `SERVICES/tasks.py`.
8. The helper calls Monnify verify by `paymentReference`, checks `paymentStatus`, `amountPaid`, `paymentMethod` and `paymentSourceInformation`, then moves the order to `PAID_PENDING_FULFILMENT`.
9. The helper creates a VTPass `request_id` in the exact required format: `YYYYMMDDHHmm` in Africa/Lagos time plus an alphanumeric suffix, at least 12 characters with the first 12 numeric. It calls `POST /api/pay` with the correct `serviceID`, `variation_code`, `phone`, `quantity: 1` and the stored `request_id`.
10. Response `code` `000` is not enough. The server reads `content.transactions.status`. `delivered` completes the order. `initiated` or `pending` keeps it in `FULFILLING` and schedules requery. `099`, timeouts and unknown shapes are treated as pending and scheduled for requery.
11. Requery uses `POST /api/requery` with the same `request_id`. Poll with backoff, for example 30 seconds, 2 minutes, 10 minutes, then every 10 minutes for up to 3 days. Stop earlier if VTPass webhook or requery reports `delivered`, `failed` or `reversed`.
12. When delivered, store the PIN and serial encrypted in `FulfilmentAttempt`, move the order to `DELIVERED`, reveal the PIN on the buyer's order page and send it by Resend email to the buyer's account email. Optionally send by SMS using the VTPass messaging API or a dedicated SMS provider, described in section 11.
13. If reversed or failed, mark `REFUND_PENDING`, create an audit note, and refund through Monnify once refunds are enabled on the account. Until the refund API is live, a staff member handles the exception from the admin list. No automatic resend of a new PIN without a new verified payment.

### 7.3 Why no Celery

`requirements.txt` has no Celery. Adding it for a three-product MVP is more machinery than the feature needs. Use `transaction.on_commit()` for the immediate post-webhook work, short `Thread` workers for fire-and-forget provider calls with a hard timeout, and a management command `python manage.py reconcile_services` run every 10 minutes by the deployment scheduler for requery and stale orders. The existing `/health` flush pattern shows where periodic work already lives in this project. Move to a real queue only when requery volume justifies it.

### 7.4 Timeout and retry discipline

- Every outbound HTTP call uses explicit connect and read timeouts, for example `(5, 20)`.
- Never retry a purchase POST with a new `request_id`. Retry only the requery with the original `request_id`. This is what prevents double purchase after a timeout.
- Use a short cache lock keyed by order reference so two concurrent webhooks cannot both start fulfilment.
- Record every outbound request and response code, with secrets stripped.

---

## 8. Provider API contracts

### 8.1 Monnify, money collection

Chosen over Paystack for this ticket size because it has no flat fee, 1.5 percent capped at ₦2,000, and same-day settlement. See the cost table in section 10.

Base URLs:

- Sandbox: `https://sandbox.monnify.com`
- Live: `https://api.monnify.com`

Authentication:

- `POST /api/v1/auth/login` with header `Authorization: Basic base64(apiKey:secretKey)`.
- Response contains `accessToken`, valid for one hour. Cache it in Redis or LocMem with a margin before expiry.
- Send `Authorization: Bearer <token>` on subsequent calls.

Initialize transaction:

- `POST /api/v1/merchant/transactions/init-transaction`
- Body: `amount` in naira, `customerName`, `customerEmail`, `customerPhoneNumber`, `paymentReference`, `paymentDescription`, `currencyCode: "NGN"`, `contractCode`, `redirectUrl`, `paymentMethods` defaulting to all.
- Response body contains `checkoutUrl` and `transactionReference`. Confirm returned amount and reference match what was sent before redirecting.
- `paymentReference` must be unique per attempt. Generate it from `ServiceOrder.reference` plus attempt number.

Verify transaction:

- `GET /api/v2/transactions/{transactionReference}` or verification by your own `paymentReference` as published in the current docs.
- Authoritative field: `paymentStatus`. Fulfil only on `PAID` and matching `amountPaid`.
- `PARTIALLY_PAID` and `PENDING` never fulfil.

Webhook:

- Configure Transaction Completion URL in the Monnify dashboard to `https://<domain>/services/webhooks/monnify/`.
- Verify `monnify-signature`. Use HMAC-SHA512 of the raw request body keyed with the client secret and `hmac.compare_digest`. Monnify's prose says SHA-512 of secret plus body, but their own published examples and SDKs use HMAC. Confirm against a sandbox vector before go live and keep both notes beside the test.
- Sandbox notifications do not include the signature header. In sandbox, gate on IP allowlist and still call verify before any state change. Never allow unsigned production webhooks.
- Whitelist `35.242.133.146` for webhook origin where infrastructure permits.
- Acknowledge with 200 immediately. Monnify retries every 5 minutes up to 12 times when it does not get a 200.
- Events to handle: `SUCCESSFUL_TRANSACTION`, `REJECTED_PAYMENT`, `FAILED_REFUND`, `SUCCESSFUL_REFUND`. Others are logged only.

Refunds:

- Refund API is not enabled by default. Email Monnify support to activate it in sandbox and live before launch.
- A payment made by virtual account cannot be refunded to that virtual account. Collect a bank account from the buyer when a refund is needed.

### 8.2 VTPass, product fulfilment

Base URLs:

- Sandbox: `https://sandbox.vtpass.com/api`
- Live: `https://vtpass.com/api`

Authentication:

- GET requests: headers `api-key` and `public-key`.
- POST requests: headers `api-key` and `secret-key`.
- Create sandbox and live accounts separately. Live API access must be requested from VTPass support after sandbox testing.

Endpoints used by the MVP:

| Purpose | Method | Endpoint |
| --- | --- | --- |
| List services | GET | `/api/services?identifier=education` |
| Variation codes | GET | `/api/service-variations?serviceID=waec` |
| Variation codes | GET | `/api/service-variations?serviceID=waec-registration` |
| Variation codes | GET | `/api/service-variations?serviceID=jamb` |
| JAMB profile check | POST | `/api/merchant-verify` |
| Purchase | POST | `/api/pay` |
| Requery | POST | `/api/requery` |
| Wallet balance | GET | `/api/balance` |
| Transaction webhook | POST | your callback URL |

Purchase payload for all three products:

```json
{
  "request_id": "202611291430abureport7f3c1",
  "serviceID": "waec",
  "variation_code": "waecdirect",
  "amount": 5250,
  "quantity": 1,
  "phone": "08011111111"
}
```

`amount` is optional because the variation code determines the price. Still send the snapshot amount so a mismatch is visible in the response and in our audit.

Product specifics:

- WAEC Token: `serviceID=waec`, response variations include codes such as `waecdirect` and names such as WASSCE. The delivered value is a PIN plus serial number.
- WAEC Registration: `serviceID=waec-registration`, variations include private candidate series with their own year and series in the name. Do not hardcode a variation code. Select the active one by `name`, `fixedPrice`, price and staff review. A 2019 example in the docs shows why stale codes are dangerous.
- JAMB EPIN: `serviceID=jamb`, variations include `utme-no-mock`, `utme-mock` and other codes. MVP sells the standard UTME PIN only. Call `/api/merchant-verify` with the candidate's profile code as `billerscode` before checkout, show the returned candidate name for confirmation, and store only the profile code and name. Never ask for or store an NIN in this app.

Response codes, from VTPass documentation:

| Code | Meaning | Server action |
| --- | --- | --- |
| `000` | Processed | Read `content.transactions.status` for the real state |
| `099` | Processing | Keep as pending, requery |
| `001` | Query response | Read status |
| `016` | Failed | Mark failed, refund |
| `091` | Not processed, not charged | Mark failed, no refund needed |
| `010`, `011`, `012` | Bad variation, arguments or product | Bug or catalogue problem, alert staff |

Inner status values: `initiated`, `pending`, `delivered`, `reversed`. Only `delivered` releases a PIN.

Webhook:

- Configure the callback URL in the VTPass dashboard. It must be HTTPS and accept a POST.
- Payload has `type` and `data`. Types in use: `transaction-update` and `variations-code-update`.
- VTPass does not sign webhooks. Treat them as hints only. On every `transaction-update`, call `/api/requery` with the stored `request_id` before changing order state.
- Acknowledge with `{"response": "success"}` and HTTP 200 promptly. VTPass retries up to five times.
- Reverse updates include `wallet_credit_id`. Store it, since it proves the supplier refunded our wallet.

### 8.3 State of the existing experiment

`SERVICE_INTERNAL/services.py` currently performs a network GET at import time and prints the result. It has no credentials, no functions and no callers. Do not import it. Replace it with a proper client module such as `SERVICE_INTERNAL/vtpass.py`, where credentials come from settings, calls happen inside functions with timeouts, and errors are raised to the caller. The same rule applies to Monnify: keep every SDK or HTTP detail in one internal module so tests can patch one path, as the project already does for Cloudinary and Resend.

---

## 9. Security model

### 9.1 Trust boundary

Trusted inputs:

- Database rows written by the server.
- Verified Monnify webhook plus a successful server-to-server verify call.
- Verified VTPass requery response.
- The signed-in user's session, for reading that user's own order only.

Untrusted inputs:

- Any price, amount, status or product identifier from the browser.
- Monnify browser redirect and SDK callback.
- VTPass webhook body on its own.
- Any query parameter claiming an order belongs to a user.
- Client-side filter values beyond display preferences.

### 9.2 Controls

- Login required for checkout and order detail. Anonymous browsing of the catalogue is allowed.
- CSRF token on the checkout POST. Webhooks are the only CSRF exempt POSTs.
- Rate limiting with the existing `is_rate_limited()` helper on checkout, resend and order-page PIN reveal. Apply an additional per-account daily cap on PIN reveals.
- Unique references and unique `request_id` with database constraints.
- `select_for_update()` around state transitions.
- Signature verification for Monnify, constant time comparison, raw body only.
- Requery for VTPass, because there is no signature.
- No raw PIN in logs, exception messages, analytics or error reports.
- Hosted payment page, so this app never handles card data and stays out of PCI card data scope.
- Input validation: Nigerian phone numbers only in MVP, profile code format checked server side, quantity fixed to 1.
- Minimum retention: keep order and payment records for accounting, keep decrypted PIN display only while the order is open, and never store the candidate's NIN.
- NDPA alignment: publish what candidate data is collected and why in the privacy policy, give buyers access to their own order records, and do not reuse profile codes for marketing.
- Admin access to PINs is not granted by default. Support staff see delivery state and cancellation reason only.

---

## 10. Cheapest source analysis

Prices checked 29 November 2026. Treat all provider prices as movable and recheck on the day of contracting.

### 10.1 Collection gateway cost by ticket size

Published local fees before VAT:

| Gateway | Local fee | Notes |
| --- | --- | --- |
| Monnify | 1.5%, capped at ₦2,000 | No flat fee. Same-day settlement by 10pm. Rates exclude VAT. |
| Paystack | 1.5% + ₦100, capped at ₦2,000 | ₦100 waived under ₦2,500. T+1 settlement. Best documentation, already proposed in `DOCS/ADVERT_PLAN.md`. |
| Flutterwave | 2%, plus 7.5% VAT on fees | No published cap. T+1. |
| Quickteller Business | 1.5%, capped at ₦2,000 | Fees subject to 7.5% commercial tax. |
| Squad | 1.2%, capped at ₦1,500, plus small gateway fee on some channels | Cheapest headline rate, weaker fit for this project's existing patterns. |

Worked example for typical MVP tickets:

| Ticket | Monnify | Paystack | Flutterwave |
| --- | --- | --- | --- |
| ₦5,250 WAEC token | ₦78.75 | ₦178.75 | ₦105 plus VAT |
| ₦7,200 JAMB EPIN | ₦108.00 | ₦208.00 | ₦144 plus VAT |
| ₦14,450 WAEC registration | ₦216.75 | ₦316.75 | ₦289 plus VAT |

Monnify saves roughly ₦100 per card transaction across the MVP basket because there is no flat fee. That is the reason for the choice. Paystack remains the fallback if Monnify onboarding, refunds or settlement fails, and the adapter boundary in section 8 makes that swap contained.

### 10.2 Supplier comparison

| Provider | Coverage for this MVP | Pricing signal | Webhook | Sandbox | Fit |
| --- | --- | --- | --- | --- | --- |
| VTPass | All three, with docs per product | Commission credited to wallet, for example ₦250 API rate on WAEC result checker; reseller rates published | Yes, unsigned | Yes | Chosen. Existing stub in the repo also points here. |
| Paybeta | JAMB with profile verification, WAEC, other education PINs | Commission schedule on dashboard | Yes | Yes | Strong backup, useful for JAMB verification comparison. |
| VTUGATE | WAEC, NECO, JAMB, NABTEB | Flat ₦10 platform fee per education transaction in API-key mode, or commission in managed mode | Yes | Yes | Good fallback if VTPass commission drops or coverage fails. |
| Direct WAEC/JAMB merchant route | Official but onboarding is restricted and slow | Set by the exam body | Depends on agreement | Usually no | Later, if volume justifies a direct relationship. |

A third-party directory claims VTPass does not support exam PINs on its API. That conflicts with VTPass's own product documentation for all three service IDs. Trust the official docs for design, but verify actual live coverage with a funded sandbox and then a single low-value live transaction before committing. Ask VTPass in writing whether resale of these PINs on an independent storefront is permitted under your account type.

### 10.3 Legal and commercial note

WAEC and JAMB PINs are regulated products. Being able to call an API is not the same as being an authorised vendor. Before launch, confirm resale rights, price ceilings, refund rules and any brand usage limits with the supplier. JAMB explicitly warns resellers not to sell above approved pricing. Do not advertise the products as official Abureport exam body PINs unless that permission exists.

---

## 11. Third-party services required

| Service | Used for | Why | MVP or later |
| --- | --- | --- | --- |
| Monnify | Card and bank transfer collection | Cheapest for these tickets, same-day settlement, webhooks, verify API | MVP |
| VTPass | WAEC, JAMB and WAEC registration PIN fulfilment, wallet, variation catalogue, requery | One integration for all three products, sandbox available | MVP |
| Resend | Receipt and PIN delivery email | Already integrated in `SERVICE_INTERNAL/email_single.py`, use the shared HTML builder | MVP |
| Redis or LocMem cache | Variation catalogue, Monnify token, idempotency locks | Already configured in settings with graceful fallback | MVP |
| Cloudflare and Render | Existing hosting and proxy layer | Already in settings via `SECURE_PROXY_SSL_HEADER` | MVP, no change |
| SMS provider | Optional PIN delivery by SMS | VTPass messaging API is available; a dedicated provider such as Termii or Africa's Talking is a fallback if delivery is unreliable | Later in MVP polish |
| Paystack | Fallback gateway | Better docs and existing proposal | Later |
| Sentry or similar | Error tracking | Useful for webhook failures, but not required to launch | Later |
| MyQuest or SdashAPI | Past questions and CBT data | Separate product line, not a fulfilment source | Later, outside scope |

No new payment SDK is required if the Monnify integration uses `requests` directly with a cached bearer token. The project already pins `requests`.

---

## 12. Environment variables

Add these to the deployment environment and keep them out of git:

```text
MONNIFY_API_KEY=
MONNIFY_SECRET_KEY=
MONNIFY_CONTRACT_CODE=
MONNIFY_BASE_URL=https://sandbox.monnify.com
MONNIFY_WEBHOOK_IP=35.242.133.146

VTPASS_API_KEY=
VTPASS_PUBLIC_KEY=
VTPASS_SECRET_KEY=
VTPASS_BASE_URL=https://sandbox.vtpass.com/api
VTPASS_WALLET_ALERT_KOBO=2000000

SERVICES_PIN_ENCRYPTION_KEY=
SERVICES_MARGIN_KOBO_WAEC_TOKEN=
SERVICES_MARGIN_KOBO_JAMB_EPIN=
SERVICES_MARGIN_KOBO_WAEC_REGISTRATION=
SERVICES_ENABLE_SMS=false
```

Use live base URLs and live keys only in production. Never fall back from live to sandbox silently, because a sandbox success would look like a delivered order with no real PIN. Add a startup check in `ServicesConfig.ready()` that warns when production credentials point at a sandbox URL.

---

## 13. UI and UX scope

### 13.1 Catalogue page

- Header with a short explanation of what the products are and that PINs are delivered after payment.
- Filter bar as HTML links or HTMX partial requests: All, WAEC, JAMB, price low to high, price high to low, available only. Use query parameters so filters are shareable and work without JavaScript.
- Grid of cards, two columns on mobile, three or four on desktop. Each card shows name, short description, current price and an availability state.
- No fake ratings, fake counters or stock urgency. `AGENT.MD` forbids them.
- Show real supplier availability only. If a variation is inactive, the card says unavailable and the buy button is disabled.

### 13.2 Product page

- What the PIN is for, what the buyer needs before buying, and where to use it after delivery.
- For JAMB, explain the profile code comes from JAMB's 55019 or 66019 SMS short code and that the server will show the candidate name for confirmation before payment.
- Form with the minimum fields. Phone number input uses `type="tel"` and `inputmode="numeric"`.
- Price and total shown from the server snapshot. No hidden fee added at checkout.
- Button label says Continue to payment, not Buy now, because payment happens on Monnify.

### 13.3 Order page

- Status in plain words: awaiting payment, confirming payment, getting your PIN, delivered, refund in progress.
- A progress indicator is allowed only when driven by real order state.
- PIN and serial shown only to the signed-in buyer, in a copyable block with a copy button, plus a note to save it.
- Resend email button with rate limiting.
- Reference number for support.

All frontend work follows the mobile rules in `AGENT.MD`: no horizontal scroll, large tap targets, no overflow, simple forms, buttons in thumb reach, no full-screen popups, no load jump.

---

## 14. Operations, reconciliation and failure handling

### 14.1 Admin surfaces

Keep admin read-mostly:

- Product and price snapshot list, with active/inactive toggle.
- Order list filterable by status, buyer, date and product.
- Fulfilment attempt detail with masked PIN and requery history.
- Webhook event ledger with duplicate count and failures.
- Wallet balance display from `/api/balance`.

Only a superuser may toggle a product or retry a refund. Ads staff and editorial staff do not get PIN access by default.

### 14.2 Reconciliation command

`python manage.py reconcile_services` does the following:

1. Requery every `FULFILLING` order older than 60 seconds.
2. Move delivered or reversed orders to the correct state.
3. Flag `PAID_PENDING_FULFILMENT` orders older than 10 minutes.
4. Check Monnify verification for `PENDING_PAYMENT` orders whose attempt is older than 10 minutes.
5. Compare VTPass wallet balance against expected float and alert when below `VTPASS_WALLET_ALERT_KOBO`.
6. Refresh variation codes for all active products and disable products whose code has disappeared.

### 14.3 Refund policy in code

- Refund only from `REFUND_PENDING`, and only once.
- Store the Monnify refund reference and the VTPass `wallet_credit_id` side by side so both sides of the reversal can be proven.
- If VTPass says `reversed` but Monnify says `PAID`, refund the buyer.
- If Monnify says underpaid, do not fulfil and do not refund a missing amount.
- If a PIN was delivered and the buyer asks for a refund, do not refund automatically. That is a staff decision.

---

## 15. Additional services for later, outside this MVP

These are deliberately not in the first build. They are listed so the data model and adapter boundary do not paint us into a corner.

### 15.1 Near term, same adapter

- NECO result checker token.
- NABTEB result checker PIN.
- NBAIS result checker.
- WAEC verification PIN for NYSC and result correction.
- JAMB Direct Entry PIN and mock-only PIN.
- Bulk purchase for schools, with one payment and many PINs, plus permission controls and CSV export.
- Result checker history per buyer, with masked PINs and reuse guidance.
- SMS delivery as a second channel.
- Paystack as a second gateway.

### 15.2 Medium term, new product lines

- WAEC, NECO and JAMB past questions through a question API such as MyQuest or SdashAPI. Published plans range from about ₦5,200 per month for JAMB only to ₦11,500 per month for all exams, with pay as you go options elsewhere.
- CBT practice mode with timed tests, explanations and weak-area analytics.
- Exam result notifications by email or WhatsApp when results drop.
- Registration reminders for JAMB and WAEC windows, using the existing Resend newsletter machinery and category subscription pattern.
- Tutoring marketplace connecting students to teachers, with TRCN verification where teacher identity is shown.
- Scholarship and admission guidance directory.
- Printable study plans and fee calculators.
- Parent accounts with consent controls for candidates.

### 15.3 Explicitly not planned

Scraping exam body portals, storing candidate results, bypassing exam body payment rules, reselling PINs without supplier permission, and any storefront that lets the browser set prices.

---

## 16. Testing plan

Tests live in `SERVICES/tests.py` using `django.test.TestCase` and `unittest.mock`, matching the rest of the project.

Minimum cases:

1. Catalogue renders two or more products and filters return the expected subset.
2. Product page price is read from the database, not from query parameters or POST data.
3. Checkout rejects an unauthenticated user and an invalid phone or profile code.
4. Checkout creates one order and one payment attempt, and calls Monnify init with the server price.
5. Payment return page never changes order status.
6. Monnify webhook with a bad signature returns 401 and changes nothing.
7. Monnify webhook with `PAID` and matching amount moves the order once. A second identical webhook is a no-op because of `WebhookEvent.dedupe_key`.
8. `PAID` with a lower amount creates `REFUND_PENDING` and never calls VTPass.
9. VTPass `code: "000"` with inner status `pending` keeps the order in `FULFILLING` and schedules requery, not delivery.
10. Requery `delivered` stores encrypted PIN data and reveals it only to the buyer.
11. Another signed-in user gets 404 on the order detail page.
12. VTPass reversal creates a refund pending state and stores `wallet_credit_id`.
13. Timeout on `/api/pay` does not create a second `request_id` on retry.
14. Variation code update webhook disables a product whose code was removed.
15. Navigation test asserts Services appears in the navbar and the active class appears on service pages.
16. Response code and amount handling follows the table in section 8.2.

Patch at the internal client module path, for example `SERVICE_INTERNAL.vtpass.requests.post`, as the project already does for Cloudinary and email.

---

## 17. Delivery phases

| Phase | Work | Exit condition |
| --- | --- | --- |
| 0 | Confirm product meaning, sign supplier terms, get sandbox keys, confirm Monnify refund activation | Written answers, no code |
| 1 | Catalogue, filters, product pages, nav item, CSS fit | Pages pass UI and nav tests |
| 2 | Models, checkout, Monnify init, return page, webhook verification and verify call | Payment tests pass with no fulfilment |
| 3 | VTPass client, catalogue sync, purchase, requery, PIN storage, delivery | Sandbox end to end purchase works |
| 4 | Refunds, reconciliation command, admin exception lists, alerts | Failure tests pass |
| 5 | Live keys, one low-value transaction per product, monitoring | Reconciliation matches all three providers |

Do not merge phase 2 into phase 3. Payment truth must be proven before any PIN is bought.

---

## 18. Open items to confirm before coding

1. Does WAEC TOKEN mean the result checker e-PIN, as this document assumes?
2. Does our VTPass account type permit resale on an independent Abureport storefront for all three service IDs?
3. Is Monnify refund API activated for sandbox and live, and can we collect a bank account for refunds from virtual account payers?
4. What margin in kobo applies to each of the three products, and who approves a price change when VTPass changes its variation amount?
5. Is SMS delivery required for launch, or is email plus on-screen PIN enough?
6. Should guest checkout be allowed? This document assumes sign-in required.
7. Should the services link be visible to anonymous visitors? This document assumes yes.

---

## 19. Sources

All sources checked 29 November 2026.

- VTPass WAEC Result Checker API: https://vtpass.com/documentation/waec-result-checker-api
- VTPass WAEC Registration API: https://vtpass.com/documentation/waec-registraton-api
- VTPass JAMB Pin Vending API: https://vtpass.com/documentation/jamb-pin-vending-api
- VTPass authentication: https://vtpass.com/documentation/authentication
- VTPass request ID format: https://vtpass.com/documentation/how-to-generate-request-id/
- VTPass response codes: https://vtpass.com/documentation/response-codes
- VTPass requery: https://vtpass.com/documentation/re-query-services
- VTPass callback introduction: https://vtpass.com/documentation/callback-api-integration/
- VTPass transaction update webhook: https://vtpass.com/documentation/transaction-update-webhook-api/
- VTPass commission table: https://www.vtpass.com/commissions
- Monnify quickstart and verification: https://developers.monnify.com/docs/collections/quickstart
- Monnify verify transactions: https://developers.monnify.com/docs/collections/manage-payments/verify-transactions
- Monnify webhooks: https://developers.monnify.com/docs/webhooks
- Monnify webhook event types: https://developers.monnify.com/docs/webhooks/event-types
- Monnify going live: https://developers.monnify.com/docs/live
- Paystack pricing: https://paystack.com/pricing
- Monnify pricing: https://monnify.com/pricing
- Flutterwave pricing comparison and published rates: https://launchpad.ng/resources/best-payment-gateways-nigeria
- VTUGATE pricing: https://vtugate.com/
- MyQuest exam API pricing: https://myquest.com.ng/api-documentation/
- SdashAPI pricing: https://sdashapi.com/pricing
- VTPass marketplace coverage note that conflicts with official docs: https://www.buildstudio.com.ng/apis/vtpass-api
