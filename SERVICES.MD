# ABUREPORT SERVICE FEATURE

## TABLE OF CONTENTS

1. [Service Feature Overview](#abureport-service-feature)
2. [Service Infrastructure](#service-infrastructure)
3. [Services (MVP)](#service-mvp)
   - [JAMB Services](#jamb)
   - [WAEC Services](#waec)
   - [NECO Services](#neco)
   - [Education Consultant Services](#education-consultant-service)
4. [Order and Transaction Management](#order-and-transaction-management)
   - [Order Status](#order-status)
   - [Order Status Flow](#order-status-flow)
   - [Transaction History and Timestamps](#transaction-history-and-timestamps)
5. [Payment Infrastructure](#payment-infrastructure)
6. [Service Fulfilment](#service-fulfilment)
7. [Customer Features](#customer-features)
8. [Administrative Features](#administrative-features)
9. [Security and Reliability](#security-and-reliability)
10. [Revenue Model](#revenue-model)
11. [Initial Release Scope (MVP)](#initial-release-scope-mvp)
12. [Release Window](#release-window)
13. [Telegram Bot Integration](#telegram-bot-integration)
    - [Bot Commands](#commands-for-the-bots)

---

## SERVICE INFRASTRUCTURE

* **Primary payment gateway:** STILL DECIDING
* **Primary merchant for tokens:** Will be decided by the agent who claim the task
* **Notification webhookurl**: Telegram to notify me(us later on) a user have paid
* **Payment verification:** Serverside verification + webhook validation + balance cnfirmation.
* **Service fulfilment:** Manual response by service_manager / admins
* **Transaction currency:** Nigerian Naira (NGN).
* **Customer access:** Verified AbuReport users.
* **Who Can Respond to Buys**: service_manager (bool in auth) OR admins

<p style="color:red;font-weight:bold;">NB: USER  NEED TO CREATE VERIFIED ACCOUNT SO WE CAN HELP TRACK ORDERS AND AVOID LOSS OF MONEY</p>
<p style="color:yellow;font-weight:bolder;">ONE TIME VERIFICATION EMAIL LINK WILL BE SENT TO EVERYONE AS A NEW FEILD WILL BE CREATED TO BE SURE THAT THE EMAIL HAVE BEEN ACTIVATED</p>

## SERVICE (MVP)

1. JAMB:
    * Jamb Epin
    * Jamb Mathematics PQ 1999 - 20000
    * Jamb Use of English PQ
    * Jamb Physics PQ
    * Jamb Chemistry PQ
    * ...
    * **QUITE COMPLEX, SO BUILD LATER**: Jamb SIM Environment(this is the only one that follow come with the codes and user buy at a fixed price of 2,000 Naira only with access based on email , crazily insane analytical annd record keeping feature)

2. WAEC
    * WAEC Result Checker
    * WAEC Mathematics PQ 2000 - 2019

3. NECO:
    * Result tokens.
   - NECO Mathematics PQ 2020 - 2099

4. **Education Consultant Service**

`This one provide list of available consultant agents we have and their mobile, NB: MAKE SURE TO ALWAYS CHECK BACK REGULARLY HERE AS ALL AGENT HERE ARE TRUSTWORHTY AND IF ANYONE OF THEM GET REMOVED FROM HERE, WE DO NOT BACK THEM AGAIN` <!--a model will house all this agents that we have -->
   * Unilag Acceptance Fee Payment.
   * Unilorin Acceptance Fee Payment
   * unilorin school fee payment


## ORDER AND TRANSACTION MANAGEMENT

* Every purchase made must generate a unique order reference id and maintain a complete transaction history as all state of the transaction should be clearly stored and The system must independently manage payment collection, payment verification and customer delivery. Human manage actual purchase of this token and any pending purchase MUST ends within <span style="color:yellow">Five</span> minutes

### ORDER STATUS

`The status feild in the db update each time but a seprate foreingkey store each state with timestamps and the auth in foreignkey so its all tracked`
* `PAYMENT_PENDING` = Service initiated and awaiting payment confirmation.
* `PAYMENT_FAILED` = Payment definitively failed or was declined by the payment gateway.
* `PAYMENT_CANCELED` = The user calcelled the payment inside their service mngt
* `PAID_PENDING_FULFILMENT` = Payment confirmed.
* `PROCESSING` = Admin and `service_manager` wil get a webhook notification, read [Telegram bOT](#TELEGRAM-BOT-INTEGRATION)
* `FUFILMENT_FAILED`: this status show with reason of failure, and a refund is initiated
* `DELIVERED` = admin or `service_manager` have fufiled the task and return the main token and additional token

```json
{
'refrence_id':  "unqiue+email+datetime",
'status': STATUS -> #ORDER-STATUS
'date_created': datetine
}
```




* `FULFILMENT_FAILED` = Supplier could not successfully fulfil the paid order. <span style="color:yellow" id="failed-fufilment">I instantly get a mail containing what happened + user who is trying to make purchase name & user get a <span style="color:orange;">service failed, please click here to initate refund or try again in 30 seconds</span>, During that time, i will quickly fix the issue as most likely, its insuficient balance issue</span>
* `DELIVERED` = Purchased service or product successfully delivered and made accessible to the customer.

* `REFUND_PENDING` = Refund process initiated and awaiting successful completion.
* `REFUNDED` = Customer's refund successfully completed.

### ORDER STATUS FLOW

A transaction does not necessarily follow one linear path. Its subsequent status depends on the outcome of payment and service fulfilment.

**Successful transaction:**

`PENDING_PAYMENT` → `PAID_PENDING_FULFILMENT` → `PROCESSING` → `DELIVERED`
```note
This will then show a popup showing their returned token and an additional `thank you for buying from us email with receipt attach showing refrence number(first five letter of email + year + month + day + hour + minute + second + milliseconds + `randomly generated five chars`)`

The refrence number is also what we will use to track each order
```

**Payment failure:**

`PENDING_PAYMENT` → `PAYMENT_FAILED`
```note
User see a payment fail and an option to try again and also an option to speak with support if error persist
```

**Fulfilment failure:**

`PENDING_PAYMENT` → `PAID_PENDING_FULFILMENT` → `PROCESSING` → `FULFILMENT_FAILED`
```note
Once fufilment fail, user get a message saying refund in progress and instantly a webhook is sent to the webhook function
```

**Fulfilment failure followed by refund:**

`FULFILMENT_FAILED` → `REFUND_PENDING` → `REFUNDED`

A fulfilment failure does not automatically trigger a refund. The system may retry the service request or initiate a manual investigation before deciding on a refund.<span style="color:red;">NOTE, THIS NEED FURTHER CLARIFICATION AND I WILL STILL DECIDE</span>

<!--NOTR; One important engineering consideration: don't automatically refund every VTpass error immediately. Some errors are ambiguous or indicate a pending transaction. First query VTpass for the final transaction status to avoid refunding a transaction that was actually fulfilled.-->

### TRANSACTION HISTORY AND TIMESTAMPS

Every order must maintain an arranged record of all status changes and important transaction events.

The system must record:

* Order creation timestamp.
* Payment initialization timestamp.
* Payment confirmation timestamp.
* Payment failure timestamp, where applicable.
* Fulfilment initiation timestamp.
* Supplier request and response timestamps.
* Fulfilment completion or failure timestamp.
* Refund initiation timestamp.
* Refund completion timestamp.

A separate `OrderStatusHistory` model will maintain every status transition, including the previous status, new status, event description and timestamp.

A transaction event log should additionally capture events that do not necessarily change the order status, such as payment verification attempts, webhook notifications, supplier timeouts and fulfilment retries.

## PAYMENT INFRASTRUCTURE

The payment system must support secure online payments through the selected payment gateway.

Core requirements:

* Server-side payment initialization.
* Unique transaction references.
* Webhook signature verification.
* Independent payment verification.
* Amount and currency validation.
* Duplicate payment prevention.
* Idempotent transaction processing.
* Payment reconciliation.
* Refund tracking and management.

An order must never be marked as paid based solely on a successful frontend redirect. Payment must be independently verified by the backend.

## SERVICE FULFILMENT

After successful payment verification, the system should initiate the appropriate fulfilment process.

Depending on the product category, fulfilment may happen through:

1. **API-based fulfilment:** Automated requests to an authorised third-party supplier(for service like waec token, jamb epin, etc)

2. **Digital delivery:** Automatic access to purchased past questions and other downloadable resources(each uploaded pq or files uploaded in that particular paid archive and each of them have a dedicated url and only users with refrence attached to that partifcular file have access to it).

3. **Manual fulfilment:** Admin-assisted delivery for services that do not yet have API integration.<!--Implementation unknown-->

* The fulfilment system must retain supplier transaction references, request details, response details and delivery information.

* Supplier timeouts must be handled carefully. Before retrying a request, the system must check the original supplier transaction to prevent duplicate purchases.

## CUSTOMER FEATURES

Registered users should have access to:

* Service catalogue and product categories .
* Product descriptions and pricing.
* Secure checkout.
* Order confirmation.
* Personal transaction history.
* Real-time order status.
* Purchased digital materials.
* PIN and token delivery details.
* Email notifications AND slack webhook for important transaction updates.
* Customer support for failed or delayed transactions.

## ADMINISTRATIVE FEATURES

Administrators should have access to:

* Product pricing and availability management.
* Order monitoring.
* Payment verification records.
* Supplier transaction records.
* Fulfilment monitoring.
* Failed transaction management.
* Refund processing and tracking.
* Sales and revenue analytics.
* Transaction history and audit logs.

## SECURITY AND RELIABILITY

The system must implement the following safeguards:

* Never expose payment gateway or supplier API credentials to the frontend.
* Encrypt sensitive supplier credentials and examination PINs where appropriate.
* Restrict access to purchased digital materials.
* Validate all payment notifications.
* Prevent duplicate payment and fulfilment processing.
* Maintain an auditable record of financial transactions.
* Implement appropriate access controls for administrators.
* Ensure that failed fulfilment does not result in an unrecorded customer payment.
* Reconcile gateway transactions against AbuReport orders.

## REVENUE MODEL

1. **Product resale margins:** Purchasing examination tokens and related services from authorised suppliers and reselling them at competitive prices.
2. **Digital product sales:** Selling jamb & o level past questions, study materials based on learning curve and time management in our inventory

**FOR SEAMLESS FLOW AND REVENUE -> ON 3RD PARTY SERVICE, ITS SET BY ADMIN -> THERE IS A DEDICATED PAGE WHERE ADMIN CAN VIEW LIVE PRICES OF ALL THIS SERVICE and also see comparism with the current price and any price profit less than 10% on red and any profit greater than 20% also on red-> AND THE OPENED ENDPOINT URL THAT GET PING (/health) AND SOON AS SET THERE IS A DIFFERENCE IN THE 10% GAIN I AM SUPPOSED TO MAKE, SEND A WEBHOOK TO THE WEBHOOK FUNCTION URL IN CHARGE OF FINANCE**

## INITIAL RELEASE SCOPE (MVP)

1. Secure payment collection.
2. JAMB and WAEC service integration, subject to supplier approval and availability.
3. Digital past-question sales.
4. Automated payment verification.
5. Order and transaction history.
6. Automated fulfilment where supported.
7. Admin order management IN THE control/.
8. Customer notifications via mail and sms.
9. Failed transaction and auto refund management.

Additional examination services, tertiary academic resources and other educational products will be introduced progressively.

## RELEASE WINDOW

**Expected release:** Before 15th of jab, 2027


# TELEGRAM BOT INTEGRATION
This bot is in charge of dedicating service notification, and other service based notification on Abureport Service: https://t.me/AbureportNotifyBot/

**COMMANDS FOR THE BOTS** : i will set each of them soon