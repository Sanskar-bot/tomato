import time

from fastapi import APIRouter, Depends, Request

from app import config
from app.auth.security import require
from app.dispatch import service as dispatch
from app.tracking import live

router = APIRouter(tags=["ops"])


async def rider_positions(cache) -> list[dict]:
    cutoff = time.time() - config.RIDER_OFFLINE_SECONDS
    ids = await cache.zrangebyscore(live.SEEN, cutoff, "+inf")
    if not ids:
        return []
    pos = await cache.geopos(live.GEO, *ids)
    return [{"rider_id": int(i), "lat": p[1], "lng": p[0]} for i, p in zip(ids, pos) if p]


@router.get("/api/public/city")
async def city(request: Request):
    """Positions for the landing page map. Labeled 'Demo simulation' in the interface."""
    cache, pool = request.app.state.redis, request.app.state.pool
    riders = await rider_positions(cache)
    restaurants = await pool.fetch("SELECT id, name, lat, lng FROM users WHERE role='restaurant' AND email LIKE '%@tomato.live'")
    return {"riders": riders[:300], "restaurants": [dict(r) for r in restaurants],
            "center": {"lat": config.DEMO_CITY_LAT, "lng": config.DEMO_CITY_LNG}}


@router.get("/api/ops/overview")
async def overview(request: Request, user: dict = Depends(require("admin"))):
    pool, cache = request.app.state.pool, request.app.state.redis
    from app.support.reasons import delay_reason
    waiting = await pool.fetch(
        """SELECT o.*, (SELECT count(*) FROM offers f WHERE f.order_id=o.id AND f.status IN ('expired','declined')) AS timeouts
           FROM orders o WHERE o.status NOT IN ('DELIVERED','CANCELLED') ORDER BY o.id LIMIT 200""")
    rows = []
    for o in waiting:
        order = {**dict(o), "paid": o["paid_at"] is not None}
        offers = [{"status": "expired"}] * o["timeouts"]
        code, why = delay_reason(order, offers, None if o["rider_id"] is None else await live.rider_position(cache, o["rider_id"]))
        rows.append({"id": o["id"], "status": o["status"], "rider_id": o["rider_id"], "paid": order["paid"],
                     "created_at": o["created_at"], "ready_at": o["ready_at"], "reason": code, "why": why})
    by_status = {r["status"]: r["n"] for r in await pool.fetch("SELECT status, count(*) n FROM orders GROUP BY status")}
    speed = await pool.fetchrow(
        """SELECT count(*) n, avg(extract(epoch FROM e.at - o.ready_at)) avg_s,
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM e.at - o.ready_at)) p50_s,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM e.at - o.ready_at)) p95_s
           FROM order_events e JOIN orders o ON o.id=e.order_id
           WHERE e.reason='rider assigned' AND e.at > now() - interval '1 hour'""")
    return {"riders": await rider_positions(cache), "orders": rows, "by_status": by_status,
            "dispatch_speed": {k: (round(float(v), 1) if v is not None else None) for k, v in dict(speed).items()},
            "safety": await dispatch.safety_counts(pool),
            "queue_length": await cache.zcard(dispatch.QUEUE),
            "worker_alive": bool(await cache.get("worker:alive"))}


@router.get("/api/ops/safety")
async def safety(request: Request):
    """Public proof query: double assignments and riders over capacity, straight from Postgres."""
    return {"counts": await dispatch.safety_counts(request.app.state.pool), "sql": dispatch.SAFETY_SQL}


@router.get("/api/ops/orders/{order_id}/dispatch")
async def why_this_rider(order_id: int, request: Request, user: dict = Depends(require("admin"))):
    rows = await request.app.state.pool.fetch(
        """SELECT f.id, f.rider_id, f.status, f.distance_m, f.created_at, f.responded_at, u.name, u.capacity
           FROM offers f JOIN users u ON u.id=f.rider_id WHERE f.order_id=$1 ORDER BY f.id""", order_id)
    return {"order_id": order_id, "offers": [dict(r) for r in rows]}
