# Tomato Live

**Know where your food is, and why.** Order dispatch and live tracking for a city doing 50,000 orders a day.

- **Live link:** _add your Render URL here after deploy_ (API docs at `/docs`, safety proof at `/api/ops/safety`)
- **Architecture:** see [ARCHITECTURE.md](ARCHITECTURE.md) for how the parts fit together.
- **Stack:** FastAPI, PostgreSQL (source of truth), Redis (rider positions, job queues, pub/sub), a separate dispatch worker process, plain JavaScript + Leaflet/OpenStreetMap front end served by the same app.

## Architecture

```
 Browser (customer / restaurant / rider / ops)
     │  REST + SSE (/api/orders/:id/track?token=…)
     ▼
 ┌──────────────── one deployable (start.sh) ─────────────────┐
 │  uvicorn app.main  ── HTTP API, SSE, static web/           │
 │  python -m app.dispatch.worker ── dispatch loop + sweeper  │
 └──────────────┬──────────────────────────────┬──────────────┘
                │                              │
        PostgreSQL (truth)                Redis (fast, rebuildable)
        users, orders, order_events,      riders:geo (GEOADD), riders:seen (ZSET)
        offers, idempotency_keys,         dispatch:queue / dispatch:expiry (delayed jobs, ZSET)
        payment_events, support_messages  order:{id}:events (pub/sub), rider:{id}:orders
```

Flow: customer places order (idempotent) → payment webhook marks it paid → restaurant ACCEPTED → READY enqueues a dispatch job → worker offers it to the nearest free online rider for 30 s → rider accepts in one locked transaction → pings stream to the customer with a live ETA → PICKED_UP → DELIVERED.

## Modules

| Folder | What it does |
|---|---|
| `app/auth` | JWT, bcrypt, role + ownership checks, demo one-tap login |
| `app/orders` | Transition table (`service.TRANSITIONS`), idempotent create, status endpoint |
| `app/dispatch` | Offer creation, accept transaction, expiry jobs, sweeper, safety SQL, worker loop |
| `app/riders` | Location pings, offers list, accept / decline |
| `app/tracking` | ETA, Redis live state, SSE stream with stream tokens |
| `app/payments` | Signed webhook, duplicate handling, mock provider |
| `app/support` | Rule-based delay reasons, grounded LLM with 4 read tools, template fallback |
| `app/eval` | `POST /api/eval/actors` test hook |
| `app/ops` | City overview, "why this rider", public safety query |
| `app/demo` | Demo simulation bots (only with `DEMO_MODE=true`) |
| `web/` | The interface |

## Required endpoints

| Endpoint | Notes |
|---|---|
| `POST /api/eval/actors` | `EVAL_MODE=true`. Creates riders (online at `near`), restaurants (3-item menu each, returned as `menu`), customers |
| `POST /api/orders` | Customer. Header `Idempotency-Key`. Body `{"restaurant_id", "items": [{"menu_item_id", "quantity"}]}` |
| `GET /api/orders/:id` | Owner or admin. Includes `timeline` |
| `POST /api/orders/:id/status` | `{"status": "ACCEPTED"}` etc. 409 for anything not in the transition table |
| `POST /api/riders/:id/location` | `{"lat","lng","heading?"}` every 5 s. Redis only |
| `GET /api/riders/:id/offers` | `{"offers": [{"offer_id","order_id", …}]}` |
| `POST /api/riders/:id/offers/:offerId/accept` | 409 `OFFER_EXPIRED` / `ORDER_ALREADY_ASSIGNED` / `RIDER_AT_CAPACITY` |
| `GET /api/orders/:id/track` | SSE: `snapshot`, `status`, `rider_assigned`, `location`, `eta`, `heartbeat`. Get a token from `POST /api/orders/:id/stream-token` |
| `POST /api/payments/webhook` | `X-Signature: t=…,v1=…` over raw bytes; duplicates return `{"duplicate": true}` |
| `POST /api/support/ask` | `{"order_id","question"}` |

Every error: `{"error": {"code", "message", "details", "request_id"}}`.

## Order states and cancellation

`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, plus `CANCELLED`.

| From → To | Who |
|---|---|
| PLACED → ACCEPTED | restaurant (owner), admin. Requires payment |
| ACCEPTED → READY | restaurant, admin. Enqueues dispatch |
| READY → PICKED_UP | assigned rider, admin |
| PICKED_UP → DELIVERED | assigned rider, admin |
| → CANCELLED | customer while PLACED; restaurant before READY; admin before PICKED_UP |

Cancelling voids pending offers, which frees the rider's reserved slot.

## Setup

```bash
cp .env.example .env            # edit DATABASE_URL / REDIS_URL
docker compose up --build       # app + postgres + redis on :8000
# or without Docker:
pip install -r requirements.txt
uvicorn app.main:app --port 8000 &   # API (creates tables, seeds demo data)
python -m app.dispatch.worker &      # dispatch worker
```

No Redis on your machine? `pip install fakeredis` then `python scripts/dev_redis.py 6390` and set `REDIS_URL=redis://localhost:6390/0` (local testing only).

Tests:

```bash
pytest tests/test_units.py                      # no database needed
python scripts/simulate.py http://localhost:8000              # correctness + 100 riders / 300 orders
python scripts/simulate.py https://<live-url> --skip-load      # correctness only against the live link
```

### Deploy (Render)

1. Push to GitHub. In Render: **New → Blueprint**, pick this repo. `render.yaml` creates the web service, Postgres and Key Value (Redis).
   **Use a 0.5 CPU web service (Starter), not Free.** The 100-rider / 300-order simulation timed out with the app limited to 0.1 CPU (Render Free) and passed at 0.5 CPU.
2. Set `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test` in the dashboard (optionally `OPENAI_API_KEY` or `GEMINI_API_KEY`).
3. Open `/health`: `{"status":"ok","worker":true}`.

Free instances sleep after 15 idle minutes; the interface says "The server is waking up" when that happens. The worker sleeps with it and its startup sweeper re-queues everything on wake.

## Environment variables

See `.env.example`. Key ones: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `PAYMENT_WEBHOOK_SECRET`, `EVAL_MODE`, `DEMO_MODE`, `OFFER_TTL_SECONDS` (30), `RIDER_OFFLINE_SECONDS` (60), `ETA_ROAD_FACTOR` (1.3), `ETA_SPEED_KMPH` (25), `ETA_PREP_MINUTES` (10), `OPENAI_API_KEY` / `GEMINI_API_KEY`.

## Demo accounts

With `DEMO_MODE=true`, every role has one-tap login in the interface (`POST /api/auth/demo {"role"}`). Emails `demo-<role>@tomato.live`, password `tomato-demo`.
- **Ember & Rice** is run by you (the demo restaurant login).
- **Leaf Bowl** and **Mustard Tiffin** are auto kitchens: they accept paid orders and mark them ready after 20 s.
- 6 **bot riders** ping, accept offers and deliver through the same code paths as people. The landing map is labeled "Demo simulation".
- **Demo and test riders are kept apart.** Accounts whose email ends with `DEMO_EMAIL_DOMAIN` (`@tomato.live`) are demo accounts. Demo riders are only offered orders from demo restaurants; riders from `/api/eval/actors` (no email) are only offered the other restaurants' orders. Without this, bots riding around the city centre would take graders' test orders.
- **The public demo admin is limited**: its token carries a `demo` claim, and it can only change orders at demo restaurants (403 `DEMO_ADMIN_LIMITED` otherwise). Admins cannot post rider locations.

## Scaling location writes

- A ping is three Redis writes in one pipeline (GEOADD, ZADD last-seen, HSET position) and a publish to the 0–2 orders that rider carries. No Postgres write per ping.
- 50,000 orders/day is far below one Redis node's limits, but for many cities: **shard keys by city** (`riders:geo:{city}`, `riders:seen:{city}`); dispatch only searches its own city, and Redis Cluster hash tags keep a city's keys on one node.
- Location history (if needed for disputes/analytics) goes to a Redis Stream and is **batch-written** to Postgres every few seconds with one multi-row INSERT, never one row per ping.

## Design decisions

- **Postgres decides, Redis remembers fast.** Assignment safety lives in Postgres row locks and unique indexes; everything in Redis can be rebuilt by the sweeper.
- **Lock order order → rider → offer** everywhere, so concurrent transactions can't deadlock.
- **A pending offer reserves a capacity slot**, so a rider can never be offered more than they can carry.
- **Plain JavaScript instead of React + Vite**: no build step, and the server serves `web/` directly. A deliberate trade for time and readability.

## Limitations

- The rider "simulate riding" toggle moves the demo device in straight lines; it is labeled as a demo device.
- ETA uses straight-line distance × road factor, not real routing.
- No batching of two orders on one route (bonus not done); capacity 2 still allows two separate orders.
- Rate limits are fixed-window per IP / per user.
- At 0.1 CPU (Render Free) the full 100/300 simulation times out; use 0.5 CPU or more.

## Connection limits

- Redis uses a `BlockingConnectionPool` capped at `REDIS_MAX_CONNECTIONS` (default 20 per process, two processes), under Render free Key Value's 50. Callers wait up to 20 s for a free connection instead of failing.
- Tracking streams share **one** pub/sub connection per process (`app/tracking/hub.py`): it pattern-subscribes to `order:*:events` and hands events to an in-memory queue per open stream. If the subscription drops, it reconnects and every open stream sends a fresh snapshot.
- Leaflet 1.9.4 is served from `web/vendor/leaflet` (BSD-2 licence included), so the map doesn't depend on a CDN.
