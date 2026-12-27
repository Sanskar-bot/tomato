# Architecture

## 1. Overview
Tomato Live takes food orders, matches each ready order to the nearest free rider, and streams the ride live to the customer.
PostgreSQL is the source of truth. Redis holds fast, rebuildable state: rider positions, job queues and live events.
A separate worker process does all dispatching. It never runs inside an HTTP request.

## 2. Diagram

```mermaid
flowchart LR
    B[Browser<br/>web/app.js] -- REST + SSE --> API
    subgraph C[One container: start.sh]
        API[FastAPI app<br/>app/main.py]
        W[Dispatch worker<br/>app/dispatch/worker.py]
    end
    API -- orders, offers, payments --> PG[(PostgreSQL)]
    W -- offers, expiry, sweeper --> PG
    API -- pings, queue, publish --> R[(Redis)]
    W -- queue, expiry jobs, GEOSEARCH --> R
    R -- "pub/sub order:*:events" --> API
```

`start.sh` starts both processes. If either one stops, the script exits, so the host restarts the container.

## 3. Modules

| Folder | Responsibility |
|---|---|
| `app/auth` | JWT (`security.make_token`, `current_user`, `require`), bcrypt, login and demo login |
| `app/orders` | Transition table and `apply_transition` (`service.py`); idempotent `create_order` (`routes.py`) |
| `app/dispatch` | `dispatch_order`, `create_offer`, `accept_offer`, `expire_due_offers`, `sweep`, safety SQL; `worker.py` loop |
| `app/riders` | Location pings, offer list, accept, decline |
| `app/tracking` | `eta.py` (ETA), `live.py` (Redis state, `record_ping`), `hub.py` (shared pub/sub), `routes.py` (SSE) |
| `app/payments` | Webhook `verify` and `process`, mock provider |
| `app/support` | `reasons.delay_reason` (rules) and `routes.ask` (model plus template) |
| `app/eval` | `POST /api/eval/actors` test hook (needs `EVAL_MODE`) |
| `app/ops` | Ops overview, "why this rider", public `/api/ops/safety` |
| `app/demo` | Demo bot riders and auto kitchens (needs `DEMO_MODE`) |
| `app/errors.py` | One error shape for every failure |
| `web/` | Plain JavaScript UI plus local Leaflet (`web/vendor/leaflet`) |

## 4. Data model (`app/schema.sql`)

| Table | Holds | Constraint and what it protects |
|---|---|---|
| `users` | Every role; riders have `capacity` | `users_email_uq` (unique email if set): one account per email. `capacity > 0` |
| `orders` | Status, `total`, `rider_id`, `paid_at`, `ready_at`, `version` | `status` CHECK: no invented status can be stored |
| `order_items` | Name and price copied at order time | `quantity > 0`, `unit_price >= 0` |
| `order_events` | Timeline: from, to, actor, reason, time | Read by the UI, AI support and ops |
| `offers` | One offer to one rider, with `expires_at` | `one_pending_offer`: at most one live offer per order. `one_accepted_offer`: at most one accepted offer per order, so the database itself blocks double assignment |
| `idempotency_keys` | Request hash and saved response | `UNIQUE (user_id, key)`: one order per key |
| `payment_events` | Every processed webhook | `event_id UNIQUE`: a payment is counted once |
| `support_messages` | Questions and answers with reason codes | |

## 5. Order lifecycle
`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, plus `CANCELLED`. `TRANSITIONS` in `app/orders/service.py` is the only list of allowed moves.

| Move | Who |
|---|---|
| PLACED → ACCEPTED | restaurant, admin (order must be paid, else 409 `PAYMENT_REQUIRED`) |
| ACCEPTED → READY | restaurant, admin (this starts dispatch) |
| READY → PICKED_UP, PICKED_UP → DELIVERED | rider, admin (a rider must be assigned) |
| PLACED → CANCELLED | customer, restaurant, admin |
| ACCEPTED → CANCELLED | restaurant, admin |
| READY → CANCELLED | admin |

`apply_transition` locks the order row, checks ownership (`check_can_view`), then the table. Anything else gets 409 `INVALID_TRANSITION`. Cancelling voids pending offers, which frees the rider's slot. The public demo admin (token claim `demo`) may only change demo restaurants' orders.

## 6. Dispatch (`app/dispatch/service.py`)
- **Queue.** Moving to READY calls `enqueue`. It adds the order to the Redis sorted set `dispatch:queue`, scored by run time. The worker's `tick` takes due jobs with `claim_due`. `ZREM` succeeds for only one caller, so a job is never handled twice. Lower order ids go first.
- **Nearest rider.** `dispatch_order` runs `online_riders_near`: a `GEOSEARCH` around the restaurant, nearest first, keeping riders seen in the last 60 s. The radius widens 2 → 5 → 10 → 25 → 50 km. It skips riders who let this order time out in the last 60 s. `same_pool` keeps demo riders on demo restaurants and test riders on the rest.
- **Offer.** `create_offer` runs one transaction. It locks the order, then the rider. It checks that the order is READY with no rider and no pending offer, and that the rider's load (orders carried plus pending offers) is below `capacity`. Then it inserts an offer that expires in 30 s. A pending offer counts as load, so it reserves a slot.
- **Expiry.** Each offer adds a delayed job to `dispatch:expiry`. `expire_due_offers` marks it expired and re-queues the order for the next rider.
- **Retry.** If no rider fits, backoff is 2 s, then 4 s, then 5 s each time. The order is re-queued, never dropped.

**The accept transaction (`accept_offer`).** It first reads the offer without a lock, to find the order and check that the offer belongs to this rider (403 `OFFER_NOT_YOURS`). Then, in one transaction, it locks the **order**, then the **rider**, then the **offer**. It accepts only if all of these hold:
- the offer is pending and not expired;
- the order is READY with no rider;
- the rider is below capacity.

If any check fails, it returns 409 with a code: `OFFER_EXPIRED`, `ORDER_ALREADY_ASSIGNED`, `ORDER_NOT_READY` or `RIDER_AT_CAPACITY`. If all pass, it marks the offer accepted, sets `orders.rider_id` and writes a timeline event.
- *No double assignment:* two accepts for the same order queue on the order row lock. The second one sees `rider_id` already set. `one_accepted_offer` is a second barrier in the database.
- *No deadlock:* every transaction that locks more than one of these rows uses the same order (order → rider → offer). `create_offer` and cancellation follow it too. Two transactions can never wait on each other in a cycle.
- *Proof:* `SAFETY_SQL` (served at `/api/ops/safety`) counts orders with two accepted offers, riders over capacity, and order/offer rider mismatches.

## 7. Live tracking
- **Ping.** `POST /api/riders/:id/location` calls `live.record_ping`. One Redis pipeline does `GEOADD riders:geo`, `ZADD riders:seen` and `HSET rider:{id}:pos`. Postgres is not touched. It then publishes `location` and a fresh `eta` to each order in `rider:{id}:orders`.
- **ETA.** `eta.estimate` adds remaining prep, rider to restaurant, and restaurant to customer, skipping finished legs. Each leg is haversine × road factor ÷ speed (env settings). It is shown as a range, such as "12 to 15 min".
- **Hub.** `tracking/hub.py` keeps one pub/sub connection per process (`PSUBSCRIBE order:*:events`). It puts each event on the queue of every stream watching that order.
- **SSE.** `GET /api/orders/:id/track` joins the hub *before* loading the snapshot, so no event is missed. It sends `snapshot`, then forwards `status`, `rider_assigned`, `location` and `eta`. It sends a `heartbeat` after 15 quiet seconds, and leaves the hub in `finally`.
- **Token.** `EventSource` cannot send headers, so `POST /api/orders/:id/stream-token` returns a 15-minute token scoped to one order (`scope=track`). `current_user` rejects it as an API token.
- **Reconnect.** The browser reconnects after 3 s and gets a new snapshot. If the hub's subscription drops, it reconnects and tells every stream to resend a snapshot.

## 8. Payments and idempotency
- **Webhook** (`payments/routes.py`). `verify` computes HMAC-SHA256 over `"<t>." + raw body bytes`. It compares in constant time (`hmac.compare_digest`) and rejects timestamps older than 5 minutes. `process` then locks the order. A known `event_id` returns `{"duplicate": true}` and changes nothing. A wrong amount gets 400. Otherwise it stores the event, sets `paid_at` and writes a timeline event. The mock "Pay" button is signed on the server, so the secret never reaches the browser.
- **Idempotency** (`orders/routes.py: create_order`). One transaction runs `INSERT INTO idempotency_keys ... ON CONFLICT DO NOTHING`. A parallel request with the same key waits on the unique index until the first commits. It then returns the saved response if the body hash matches, or 409 `IDEMPOTENCY_KEY_REUSED` if not. If creation fails, the key row rolls back with it. The server computes `total` from menu prices.

## 9. AI support (`app/support`)
- `reasons.delay_reason` picks the reason with fixed rules: `PAYMENT_PENDING`, `RESTAURANT_SLOW`, `NO_RIDER_AVAILABLE`, `OFFERS_TIMED_OUT`, `RIDER_FAR`, `ON_TIME` or `UNKNOWN`.
- `gather_facts` loads the order through `load_order`, which enforces ownership.
- `ask_model` gives the model four read-only tools: `get_order`, `get_timeline`, `get_rider_position` and `get_eta`. They take no arguments and return facts already loaded for this one order. The model only words the answer.
- `grounded` throws away any answer that claims delivered, cancelled or picked up when the timeline never reached that status.
- With no API key, a failed call, or a rejected answer, `template_answer` builds the reply from the same facts.

## 10. Failure cases

| Case | What happens |
|---|---|
| Worker restart | `main()` runs `sweep` at startup. It expires lost offers, re-queues READY orders with no rider and no live offer, drops silent riders, and rebuilds `rider:{id}:orders` from Postgres. The sweep then repeats every 5 s. |
| Redis restart | Postgres still has every order and offer. The sweeper refills the queues. Riders reappear on their next ping (every 5 s). The hub reconnects and streams resend snapshots. Redis errors after a commit are logged, not returned to the client. |
| Late accept | The offer is expired (by the job, or inside the accept transaction), so the rider gets 409 `OFFER_EXPIRED`. The order has already been re-queued for the next rider. |
| Duplicate webhook | `event_id` is already in `payment_events`, so the reply is `{"duplicate": true}` with no change. |
| No free rider | Backoff of 2, 4, then 5 s, and the order is re-queued. It waits until a rider frees up. |

## 11. Trade-offs and limits
- **Plain JavaScript, not React + Vite.** There is no build step and the app serves `web/` directly. The brief asked for React; this was chosen for time and readability.
- **Straight-line ETA.** Haversine × road factor, not real road routing.
- **One worker.** Dispatch runs in one worker process. Job claiming is safe for more workers, but demo bots would then run twice.
- **Demo riders are kept apart from test riders** (`same_pool`). Otherwise demo bots near the city centre would take graders' test orders.
- **CPU.** The 100-rider / 300-order simulation timed out at 0.1 CPU (Render Free) and passed at 0.5 CPU. `render.yaml` asks for the `starter` plan.
- City sharding and batched location history are described in the README as scaling plans. They are not built.

## 12. AI assistance
AI coding tools were used to write and review this project, including the code, tests and documents. The developer reviewed the design and is responsible for it.
