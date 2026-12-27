"""Demo simulation only (DEMO_MODE). Bot riders send real pings and use the real accept and
status code paths; two 'auto kitchens' accept paid orders and mark them ready. Nothing is faked
in the database: every change goes through the same functions a person would trigger."""
import asyncio
import logging
import math
import random

from app import config
from app.dispatch import service as dispatch
from app.orders import service as orders
from app.tracking import live
from app.tracking.eta import haversine_km

log = logging.getLogger("tomato.bots")
STEP_KM = 0.12  # per 5 s tick, faster than real life so the demo finishes in minutes


def step(pos, target):
    d = haversine_km(pos[0], pos[1], target[0], target[1])
    heading = (math.degrees(math.atan2(target[1] - pos[1], target[0] - pos[0])) + 360) % 360
    if d <= STEP_KM:
        return target, heading, True
    f = STEP_KM / d
    return (pos[0] + (target[0] - pos[0]) * f, pos[1] + (target[1] - pos[1]) * f), heading, False


async def tick(pool, cache, wander: dict):
    bots = await pool.fetch("SELECT id, lat, lng FROM users WHERE email LIKE 'bot-rider-%'")
    for b in bots:
        rid = b["id"]
        user = {"id": rid, "role": "rider"}
        p = await live.rider_position(cache, rid)
        pos = (p["lat"], p["lng"]) if p else (b["lat"], b["lng"])
        for offer in await pool.fetch(
                "SELECT id FROM offers WHERE rider_id=$1 AND status='pending' AND expires_at>now() AND created_at < now() - interval '3 seconds'", rid):
            try:
                await dispatch.accept_offer(pool, cache, rid, offer["id"])
            except Exception as exc:
                log.info("bot %s could not accept: %s", rid, exc)
        job = await pool.fetchrow(
            """SELECT o.id, o.status, o.lat, o.lng, r.lat rlat, r.lng rlng FROM orders o JOIN users r ON r.id=o.restaurant_id
               WHERE o.rider_id=$1 AND o.status IN ('READY','PICKED_UP') ORDER BY o.id LIMIT 1""", rid)
        if job:
            target = (job["rlat"], job["rlng"]) if job["status"] == "READY" else (job["lat"], job["lng"])
            pos, heading, arrived = step(pos, target)
            if arrived:
                nxt = "PICKED_UP" if job["status"] == "READY" else "DELIVERED"
                try:
                    await orders.apply_transition(pool, cache, job["id"], user, nxt, "demo bot")
                except Exception as exc:
                    log.info("bot %s transition failed: %s", rid, exc)
        else:
            target = wander.get(rid)
            if not target or haversine_km(*pos, *target) < 0.05:
                target = wander[rid] = (config.DEMO_CITY_LAT + random.uniform(-0.025, 0.025),
                                        config.DEMO_CITY_LNG + random.uniform(-0.025, 0.025))
            pos, heading, _ = step(pos, target)
        await live.record_ping(cache, rid, pos[0], pos[1], heading)

    kitchens = await pool.fetch("SELECT id FROM users WHERE email LIKE 'bot-kitchen-%'")
    for k in kitchens:
        user = {"id": k["id"], "role": "restaurant"}
        for o in await pool.fetch(
                """SELECT id, status FROM orders WHERE restaurant_id=$1 AND
                   ((status='PLACED' AND paid_at IS NOT NULL) OR (status='ACCEPTED' AND accepted_at < now() - interval '20 seconds'))""",
                k["id"]):
            try:
                await orders.apply_transition(pool, cache, o["id"], user,
                                              "ACCEPTED" if o["status"] == "PLACED" else "READY", "auto kitchen (demo)")
            except Exception as exc:
                log.info("kitchen %s transition failed: %s", k["id"], exc)


async def run(pool, cache):
    wander: dict = {}
    while True:
        try:
            await tick(pool, cache, wander)
        except Exception:
            log.exception("bot tick failed")
        await asyncio.sleep(5)
