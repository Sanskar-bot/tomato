"""Test hooks for graders. Disabled unless EVAL_MODE=true."""
import random

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app import config
from app.auth.security import make_token
from app.errors import AppError
from app.tracking import live

router = APIRouter(prefix="/api/eval", tags=["eval"])


class Near(BaseModel):
    lat: float = Field(ge=-84, le=84)    # room for jitter inside Redis GEO limits
    lng: float = Field(ge=-179, le=179)


class ActorsIn(BaseModel):
    riders: int = Field(default=0, ge=0, le=2000)
    restaurants: int = Field(default=0, ge=0, le=500)
    customers: int = Field(default=0, ge=0, le=5000)
    near: Near = Field(default_factory=lambda: Near(lat=config.DEMO_CITY_LAT, lng=config.DEMO_CITY_LNG))
    rider_capacity: int = Field(default=2, ge=1, le=10)


def jitter(near: Near, rng, spread=0.02):
    return near.lat + rng.uniform(-spread, spread), near.lng + rng.uniform(-spread, spread)


async def insert_users(conn, role, points, capacity=None):
    rows = await conn.fetch(
        """INSERT INTO users(role, capacity, lat, lng, name)
           SELECT $1, $2, p.lat, p.lng, $1 || ' (eval)' FROM unnest($3::float8[], $4::float8[]) AS p(lat, lng)
           RETURNING id""", role, capacity, [p[0] for p in points], [p[1] for p in points])
    return [r["id"] for r in rows]


@router.post("/actors")
async def actors(body: ActorsIn, request: Request):
    if not config.EVAL_MODE:
        raise AppError(404, "NOT_FOUND", "Eval hooks are off. Set EVAL_MODE=true.")
    rng = random.Random()
    pool, cache = request.app.state.pool, request.app.state.redis
    async with pool.acquire() as conn, conn.transaction():
        rider_pts = [jitter(body.near, rng) for _ in range(body.riders)]
        riders = await insert_users(conn, "rider", rider_pts, body.rider_capacity)
        restaurants = await insert_users(conn, "restaurant", [jitter(body.near, rng) for _ in range(body.restaurants)])
        customers = await insert_users(conn, "customer", [jitter(body.near, rng) for _ in range(body.customers)])
        if restaurants:
            await conn.execute(
                """INSERT INTO menu_items(restaurant_id, name, price)
                   SELECT r, m.name, m.price FROM unnest($1::bigint[]) AS r,
                   (VALUES ('Thali', 200.00), ('Dosa', 120.00), ('Lassi', 60.00)) AS m(name, price)""", restaurants)
        menus = await conn.fetch(
            "SELECT id, restaurant_id, name, price FROM menu_items WHERE restaurant_id = ANY($1) ORDER BY id", restaurants)
    # Riders start online at their starting point; they go offline if they never ping within 60 s.
    for rid, (lat, lng) in zip(riders, rider_pts):
        await live.record_ping(cache, rid, lat, lng)
    menu_by = {}
    for m in menus:
        menu_by.setdefault(m["restaurant_id"], []).append({"id": m["id"], "name": m["name"], "price": float(m["price"])})
    return {
        "riders": [{"id": i, "token": make_token(i, "rider"), "capacity": body.rider_capacity,
                    "lat": p[0], "lng": p[1]} for i, p in zip(riders, rider_pts)],
        "restaurants": [{"id": i, "token": make_token(i, "restaurant"), "menu": menu_by.get(i, [])} for i in restaurants],
        "customers": [{"id": i, "token": make_token(i, "customer")} for i in customers],
    }
