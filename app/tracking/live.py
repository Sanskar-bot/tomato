"""Redis-side live state: per-order metadata, rider positions and pub/sub events."""
import json
import logging
import time

from app import config
from app.tracking.eta import estimate

log = logging.getLogger("tomato.live")

GEO = "riders:geo"     # GEOADD position of every online rider
SEEN = "riders:seen"   # sorted set: rider id -> last ping (unix seconds)


def channel(order_id: int) -> str:
    return f"order:{order_id}:events"


async def publish(cache, order_id: int, event: str, data: dict) -> None:
    try:
        await cache.publish(channel(order_id), json.dumps({"event": event, "data": data}, default=str))
    except Exception:
        log.exception("publish failed event=%s order_id=%s", event, order_id)


async def refresh_meta(pool, cache, order_id: int) -> dict | None:
    """Cache what a location ping needs to compute ETA, so pings never touch Postgres."""
    row = await pool.fetchrow(
        """SELECT o.status, o.rider_id, o.lat, o.lng, o.accepted_at, r.lat AS rlat, r.lng AS rlng
           FROM orders o JOIN users r ON r.id = o.restaurant_id WHERE o.id=$1""", order_id)
    if not row:
        return None
    meta = {"status": row["status"], "rider_id": row["rider_id"],
            "restaurant": [row["rlat"], row["rlng"]] if row["rlat"] is not None else None,
            "customer": [row["lat"], row["lng"]] if row["lat"] is not None else None,
            "accepted_at": row["accepted_at"].isoformat() if row["accepted_at"] else None}
    await cache.set(f"order:{order_id}:meta", json.dumps(meta), ex=6 * 3600)
    return meta


async def rider_position(cache, rider_id: int | None) -> dict | None:
    if not rider_id:
        return None
    pos = await cache.hgetall(f"rider:{rider_id}:pos")
    if not pos:
        return None
    at = float(pos["at"])
    return {"rider_id": rider_id, "lat": float(pos["lat"]), "lng": float(pos["lng"]),
            "heading": float(pos["heading"]) if pos.get("heading") else None,
            "at": at, "age_seconds": round(time.time() - at, 1),
            "online": time.time() - at < config.RIDER_OFFLINE_SECONDS}


def eta_from_meta(meta: dict, rider: dict | None) -> dict | None:
    point = (rider["lat"], rider["lng"]) if rider else None
    return estimate(meta["status"],
                    tuple(meta["restaurant"]) if meta.get("restaurant") else None,
                    tuple(meta["customer"]) if meta.get("customer") else None,
                    point, meta.get("accepted_at"))


async def get_meta(pool, cache, order_id: int) -> dict | None:
    raw = await cache.get(f"order:{order_id}:meta")
    return json.loads(raw) if raw else await refresh_meta(pool, cache, order_id)


async def compute_eta(pool, cache, order_id: int) -> dict | None:
    meta = await get_meta(pool, cache, order_id)
    if not meta:
        return None
    return eta_from_meta(meta, await rider_position(cache, meta.get("rider_id")))


async def publish_eta(pool, cache, order_id: int) -> None:
    eta = await compute_eta(pool, cache, order_id)
    if eta:
        await publish(cache, order_id, "eta", {"order_id": order_id, **eta})


async def record_ping(cache, rider_id: int, lat: float, lng: float, heading: float | None = None) -> dict:
    """One rider ping: Redis only. Then push location + ETA to the orders this rider carries."""
    now = time.time()
    pos = {"lat": lat, "lng": lng, "at": now}
    if heading is not None:
        pos["heading"] = heading
    async with cache.pipeline(transaction=False) as pipe:
        pipe.geoadd(GEO, (lng, lat, str(rider_id)))
        pipe.zadd(SEEN, {str(rider_id): now})
        pipe.hset(f"rider:{rider_id}:pos", mapping=pos)
        pipe.expire(f"rider:{rider_id}:pos", 24 * 3600)
        pipe.smembers(f"rider:{rider_id}:orders")
        results = await pipe.execute()
    order_ids = results[-1]
    rider = {"rider_id": rider_id, "lat": lat, "lng": lng, "heading": heading, "at": now, "age_seconds": 0, "online": True}
    for oid in order_ids:
        await publish(cache, int(oid), "location", rider)
        raw = await cache.get(f"order:{oid}:meta")
        if raw:
            eta = eta_from_meta(json.loads(raw), rider)
            if eta:
                await publish(cache, int(oid), "eta", {"order_id": int(oid), **eta})
    return {"ok": True, "orders_notified": len(order_ids)}
