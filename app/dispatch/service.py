"""Dispatch: find the nearest free rider, offer one order to one rider at a time, handle expiry.

Lock order is always: order row -> rider row -> offer row. Every transaction that touches
more than one of them follows it, so two transactions can never wait on each other in a cycle."""
import logging
import time

from redis.exceptions import RedisError

from app import config
from app.errors import AppError
from app.orders import service as orders
from app.tracking import live

log = logging.getLogger("tomato.dispatch")

QUEUE = "dispatch:queue"    # sorted set: order id -> when to try dispatching it
EXPIRY = "dispatch:expiry"  # sorted set: offer id -> when the offer expires (the delayed job)

RIDER_LOAD_SQL = """
SELECT (SELECT count(*) FROM orders WHERE rider_id=$1 AND status IN ('READY','PICKED_UP'))
     + (SELECT count(*) FROM offers WHERE rider_id=$1 AND status='pending' AND expires_at > now())"""


async def enqueue(cache, order_id: int, delay: float = 0.0, only_if_missing=False) -> None:
    await cache.zadd(QUEUE, {str(order_id): time.time() + delay}, nx=only_if_missing)


async def claim_due(cache, key: str, limit: int = 50) -> list[int]:
    """Take due jobs. ZREM returns 1 only for the caller that removed it, so two workers never share a job."""
    ids = await cache.zrangebyscore(key, 0, time.time(), start=0, num=limit)
    claimed = []
    for i in ids:
        if await cache.zrem(key, i):
            claimed.append(int(i))
    return claimed


async def online_riders_near(cache, lat: float, lng: float, radius_km: float) -> list[tuple[int, float]]:
    found = await cache.geosearch(live.GEO, longitude=lng, latitude=lat, radius=radius_km,
                                  unit="km", sort="ASC", withdist=True)
    if not found:
        return []
    seen = await cache.zmscore(live.SEEN, [m for m, _ in found])
    cutoff = time.time() - config.RIDER_OFFLINE_SECONDS
    return [(int(m), float(d)) for (m, d), s in zip(found, seen) if s is not None and s >= cutoff]


async def same_pool(pool, candidates, demo_restaurant: bool):
    """Demo riders only serve demo restaurants; every other rider only serves the rest.
    This keeps demo bots from taking graders' test orders. One query per radius step."""
    if not candidates:
        return []
    allowed = {r["id"] for r in await pool.fetch(
        """SELECT id FROM users WHERE id = ANY($1)
           AND (right(coalesce(email, ''), length($2)) = $2) = $3""",
        [rid for rid, _ in candidates], config.DEMO_EMAIL_DOMAIN, demo_restaurant)}
    return [(rid, d) for rid, d in candidates if rid in allowed]


async def create_offer(pool, order_id: int, rider_id: int, distance_km: float):
    async with pool.acquire() as conn, conn.transaction():
        order = await conn.fetchrow("SELECT status, rider_id FROM orders WHERE id=$1 FOR UPDATE", order_id)
        if not order or order["status"] != "READY" or order["rider_id"] is not None:
            return None
        rider = await conn.fetchrow("SELECT capacity FROM users WHERE id=$1 AND role='rider' FOR UPDATE", rider_id)
        if not rider:
            return None
        await conn.execute(
            "UPDATE offers SET status='expired', responded_at=now() WHERE order_id=$1 AND status='pending' AND expires_at<=now()",
            order_id)
        if await conn.fetchval("SELECT 1 FROM offers WHERE order_id=$1 AND status='pending'", order_id):
            return None  # someone else already has a live offer for this order
        if await conn.fetchval(RIDER_LOAD_SQL, rider_id) >= (rider["capacity"] or 1):
            return None  # a pending offer reserves a slot, so this counts offers too
        return await conn.fetchrow(
            f"""INSERT INTO offers(order_id, rider_id, expires_at, distance_m)
               VALUES ($1,$2, now() + interval '{int(config.OFFER_TTL_SECONDS)} seconds', $3)
               RETURNING id, expires_at""", order_id, rider_id, int(distance_km * 1000))


async def dispatch_order(pool, cache, order_id: int) -> bool:
    """Try to offer one READY order to the nearest free rider. Returns True if an offer went out."""
    order = await pool.fetchrow(
        """SELECT o.status, o.rider_id, o.dispatch_attempts, r.lat, r.lng,
                  right(coalesce(r.email, ''), length($2)) = $2 AS demo_restaurant
           FROM orders o JOIN users r ON r.id=o.restaurant_id WHERE o.id=$1""", order_id, config.DEMO_EMAIL_DOMAIN)
    if not order or order["status"] != "READY" or order["rider_id"] is not None:
        return False
    if await pool.fetchval("SELECT 1 FROM offers WHERE order_id=$1 AND status='pending' AND expires_at>now()", order_id):
        return False
    # Riders who let this order time out recently go to the back of the line.
    recent = {r["rider_id"] for r in await pool.fetch(
        f"""SELECT rider_id FROM offers WHERE order_id=$1 AND status IN ('expired','declined')
            AND created_at > now() - interval '{int(config.OFFER_RETRY_COOLDOWN_SECONDS)} seconds'""", order_id)}
    lat = order["lat"] if order["lat"] is not None else config.DEMO_CITY_LAT
    lng = order["lng"] if order["lng"] is not None else config.DEMO_CITY_LNG
    tried: set[int] = set()
    for radius in config.DISPATCH_RADII_KM:  # widen the search step by step
        candidates = [(rid, d) for rid, d in await online_riders_near(cache, lat, lng, radius)
                      if rid not in tried and rid not in recent]
        candidates = await same_pool(pool, candidates, order["demo_restaurant"])
        for rider_id, dist in candidates:
            tried.add(rider_id)
            offer = await create_offer(pool, order_id, rider_id, dist)
            if offer:
                await cache.zadd(EXPIRY, {str(offer["id"]): offer["expires_at"].timestamp()})
                log.info("offer=%s order=%s rider=%s dist_km=%.2f radius_km=%s",
                         offer["id"], order_id, rider_id, dist, radius)
                return True
    # Nobody free: never drop the order, retry with backoff.
    attempts = order["dispatch_attempts"] + 1
    delay = min(config.DISPATCH_BACKOFF_MAX_SECONDS, config.DISPATCH_BACKOFF_BASE_SECONDS * (2 ** min(attempts - 1, 5)))
    await pool.execute(
        f"UPDATE orders SET dispatch_attempts=$2, next_dispatch_at=now() + interval '{delay} seconds' WHERE id=$1",
        order_id, attempts)
    await enqueue(cache, order_id, delay)
    return False


async def accept_offer(pool, cache, rider_id: int, offer_id: int) -> dict:
    pre = await pool.fetchrow("SELECT order_id, rider_id FROM offers WHERE id=$1", offer_id)
    if not pre:
        raise AppError(404, "OFFER_NOT_FOUND", f"No offer with id {offer_id}.")
    if pre["rider_id"] != rider_id:
        raise AppError(403, "OFFER_NOT_YOURS", "This offer was made to a different rider.")
    order_id = pre["order_id"]
    expired_now = False
    async with pool.acquire() as conn, conn.transaction():
        order = await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE", order_id)
        rider = await conn.fetchrow("SELECT capacity FROM users WHERE id=$1 FOR UPDATE", rider_id)
        offer = await conn.fetchrow(
            "SELECT status, expires_at <= now() AS is_expired FROM offers WHERE id=$1 FOR UPDATE", offer_id)
        if offer["status"] == "pending" and offer["is_expired"]:
            await conn.execute("UPDATE offers SET status='expired', responded_at=now() WHERE id=$1", offer_id)
            expired_now = True
        elif offer["status"] != "pending":
            code = "OFFER_EXPIRED" if offer["status"] == "expired" else "OFFER_NOT_PENDING"
            raise AppError(409, code, f"This offer is already {offer['status']}.")
        else:
            if order["status"] != "READY":
                raise AppError(409, "ORDER_NOT_READY", f"The order is {order['status']}, so it cannot be accepted.")
            if order["rider_id"] is not None:
                raise AppError(409, "ORDER_ALREADY_ASSIGNED", "Another rider already has this order.")
            active = await conn.fetchval(
                "SELECT count(*) FROM orders WHERE rider_id=$1 AND status IN ('READY','PICKED_UP')", rider_id)
            if active >= (rider["capacity"] or 1):
                raise AppError(409, "RIDER_AT_CAPACITY", "You are carrying as many orders as you can.")
            await conn.execute("UPDATE offers SET status='accepted', responded_at=now() WHERE id=$1", offer_id)
            order = await conn.fetchrow(
                "UPDATE orders SET rider_id=$2, version=version+1, updated_at=now() WHERE id=$1 RETURNING *",
                order_id, rider_id)
            await conn.execute(
                """INSERT INTO order_events(order_id, from_status, to_status, actor, reason)
                   VALUES ($1,'READY','READY',$2,'rider assigned')""", order_id, f"rider:{rider_id}")
    # The change is committed. If Redis fails now, log it and still report success: the sweeper repairs Redis.
    try:
        if expired_now:
            await enqueue(cache, order_id)
        else:
            await cache.zrem(EXPIRY, str(offer_id))
            await cache.sadd(f"rider:{rider_id}:orders", order_id)
            await live.refresh_meta(pool, cache, order_id)
            await live.publish(cache, order_id, "rider_assigned",
                               {"order_id": order_id, "rider_id": rider_id, "rider": await live.rider_position(cache, rider_id)})
            await live.publish_eta(pool, cache, order_id)
    except RedisError:
        log.exception("redis follow-up failed after accept offer=%s order=%s", offer_id, order_id)
    if expired_now:
        raise AppError(409, "OFFER_EXPIRED", "Too late: this offer expired and moved to another rider.")
    return orders.order_json(order)


async def decline_offer(pool, cache, rider_id: int, offer_id: int) -> dict:
    row = await pool.fetchrow(
        """UPDATE offers SET status='declined', responded_at=now()
           WHERE id=$1 AND rider_id=$2 AND status='pending' RETURNING order_id""", offer_id, rider_id)
    if not row:
        raise AppError(409, "OFFER_NOT_PENDING", "This offer is no longer open.")
    await cache.zrem(EXPIRY, str(offer_id))
    await enqueue(cache, row["order_id"])
    return {"offer_id": offer_id, "status": "declined"}


async def expire_due_offers(pool, cache) -> int:
    """The delayed job: each offer has a job at its expiry time. Expire it and try the next rider."""
    count = 0
    for offer_id in await claim_due(cache, EXPIRY, 200):
        row = await pool.fetchrow(
            """UPDATE offers SET status='expired', responded_at=now()
               WHERE id=$1 AND status='pending' AND expires_at<=now() RETURNING order_id""", offer_id)
        if row:
            await enqueue(cache, row["order_id"])
            count += 1
    return count


async def sweep(pool, cache) -> None:
    """Safety net that also runs on startup: fixes anything lost if Redis or the worker restarted."""
    # 1. Offers whose expiry job was lost.
    for row in await pool.fetch(
            """UPDATE offers SET status='expired', responded_at=now()
               WHERE status='pending' AND expires_at <= now() - interval '2 seconds' RETURNING order_id"""):
        await enqueue(cache, row["order_id"])
    # 2. READY orders with no rider and no live offer go back on the queue.
    for row in await pool.fetch(
            """SELECT o.id FROM orders o WHERE o.status='READY' AND o.rider_id IS NULL
               AND NOT EXISTS (SELECT 1 FROM offers f WHERE f.order_id=o.id AND f.status='pending' AND f.expires_at>now())"""):
        await enqueue(cache, row["id"], only_if_missing=True)
    # 3. Riders silent for 60 s are offline.
    cutoff = time.time() - config.RIDER_OFFLINE_SECONDS
    stale = await cache.zrangebyscore(live.SEEN, 0, cutoff)
    if stale:
        await cache.zrem(live.SEEN, *stale)
        await cache.zrem(live.GEO, *stale)
    # 4. Rebuild rider -> orders sets (used to fan out pings) from Postgres.
    for row in await pool.fetch("SELECT id, rider_id FROM orders WHERE rider_id IS NOT NULL AND status IN ('READY','PICKED_UP')"):
        await cache.sadd(f"rider:{row['rider_id']}:orders", row["id"])


SAFETY_SQL = {
    "double_assignments": """SELECT count(*) FROM (SELECT order_id FROM offers WHERE status='accepted'
                              GROUP BY order_id HAVING count(*) > 1) x""",
    "orders_rider_mismatch": """SELECT count(*) FROM orders o JOIN offers f ON f.order_id=o.id AND f.status='accepted'
                                 WHERE o.rider_id IS DISTINCT FROM f.rider_id""",
    "riders_over_capacity": """SELECT count(*) FROM (SELECT o.rider_id FROM orders o JOIN users u ON u.id=o.rider_id
                                WHERE o.status IN ('READY','PICKED_UP') GROUP BY o.rider_id, u.capacity
                                HAVING count(*) > u.capacity) x""",
    "orders_with_two_pending_offers": """SELECT count(*) FROM (SELECT order_id FROM offers WHERE status='pending'
                                          GROUP BY order_id HAVING count(*) > 1) x""",
}


async def safety_counts(pool) -> dict:
    return {name: await pool.fetchval(sql) for name, sql in SAFETY_SQL.items()}
