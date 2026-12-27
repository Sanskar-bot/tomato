from decimal import Decimal

from fastapi import APIRouter, Body, Depends, Header, Request
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, model_validator

from app.auth.security import current_user, require
from app.errors import AppError
from app.orders import service
from app.tracking import live

router = APIRouter(tags=["orders"])


class ItemIn(BaseModel):
    menu_item_id: int | None = Field(default=None, examples=[1])
    quantity: int = Field(default=1, ge=1, le=50)

    @model_validator(mode="before")
    @classmethod
    def accept_aliases(cls, data):
        # Accept {"item_id"} or {"id"} as well as {"menu_item_id"}.
        if isinstance(data, dict) and data.get("menu_item_id") is None:
            data = {**data, "menu_item_id": data.get("item_id", data.get("id"))}
        return data


class OrderIn(BaseModel):
    restaurant_id: int = Field(examples=[2])
    items: list[ItemIn] = Field(min_length=1, max_length=100, examples=[[{"menu_item_id": 1, "quantity": 2}]])
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    address: str | None = Field(default=None, max_length=300)


class StatusIn(BaseModel):
    status: str = Field(examples=["ACCEPTED"])
    reason: str | None = Field(default=None, max_length=300)


@router.get("/api/restaurants")
async def restaurants(request: Request):
    pool = request.app.state.pool
    rows = await pool.fetch("SELECT id, name, lat, lng FROM users WHERE role='restaurant' AND email LIKE '%@tomato.live' ORDER BY id")
    items = await pool.fetch(
        "SELECT id, restaurant_id, name, price FROM menu_items WHERE available AND restaurant_id = ANY($1) ORDER BY id",
        [r["id"] for r in rows])
    out = []
    for r in rows:
        menu = [{"id": i["id"], "name": i["name"], "price": float(i["price"])} for i in items if i["restaurant_id"] == r["id"]]
        out.append({**dict(r), "menu": menu})
    return {"restaurants": out}


@router.get("/api/restaurants/{restaurant_id}/menu")
async def menu(restaurant_id: int, request: Request):
    items = await request.app.state.pool.fetch(
        "SELECT id, name, price FROM menu_items WHERE restaurant_id=$1 AND available ORDER BY id", restaurant_id)
    return {"items": [{"id": i["id"], "name": i["name"], "price": float(i["price"])} for i in items]}


@router.post("/api/orders", status_code=201)
async def create_order(
    request: Request,
    body: OrderIn = Body(openapi_examples={"basic": {"value": {"restaurant_id": 2, "items": [{"menu_item_id": 1, "quantity": 2}]}}}),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require("customer")),
):
    if not idempotency_key or len(idempotency_key) > 200:
        raise AppError(400, "IDEMPOTENCY_KEY_REQUIRED", "Send an 'Idempotency-Key' header (any unique string per order).")
    req_hash = service.request_hash(body.model_dump())
    pool, cache = request.app.state.pool, request.app.state.redis
    async with pool.acquire() as conn, conn.transaction():
        # If another request holds this key, this INSERT waits for it to finish, then does nothing.
        claimed = await conn.fetchval(
            """INSERT INTO idempotency_keys(user_id, key, request_hash) VALUES ($1,$2,$3)
               ON CONFLICT (user_id, key) DO NOTHING RETURNING 1""", user["id"], idempotency_key, req_hash)
        if not claimed:
            saved = await conn.fetchrow(
                "SELECT request_hash, response, status_code FROM idempotency_keys WHERE user_id=$1 AND key=$2",
                user["id"], idempotency_key)
            if saved["request_hash"] != req_hash:
                raise AppError(409, "IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was used with a different body. Use a new key.")
            if saved["response"] is None:
                raise AppError(409, "IDEMPOTENCY_IN_PROGRESS", "The first request with this key is still running. Retry shortly.")
            return JSONResponse(saved["response"], status_code=saved["status_code"] or 201)

        restaurant = await conn.fetchrow("SELECT id FROM users WHERE id=$1 AND role='restaurant'", body.restaurant_id)
        if not restaurant:
            raise AppError(422, "RESTAURANT_NOT_FOUND", f"No restaurant with id {body.restaurant_id}.")
        ids = [i.menu_item_id for i in body.items]
        menu_rows = {m["id"]: m for m in await conn.fetch(
            "SELECT id, name, price FROM menu_items WHERE id = ANY($1) AND restaurant_id=$2 AND available",
            ids, body.restaurant_id)}
        missing = [i for i in ids if i not in menu_rows]
        if missing:
            raise AppError(422, "ITEM_NOT_ON_MENU", "Some items are not on this restaurant's menu.", {"menu_item_ids": missing})
        # The server computes the total; the client never sends a price.
        total = sum((Decimal(menu_rows[i.menu_item_id]["price"]) * i.quantity for i in body.items), Decimal("0"))
        customer = await conn.fetchrow("SELECT lat, lng FROM users WHERE id=$1", user["id"])
        lat = body.lat if body.lat is not None else (customer["lat"] if customer else None)
        lng = body.lng if body.lng is not None else (customer["lng"] if customer else None)
        row = await conn.fetchrow(
            """INSERT INTO orders(customer_id, restaurant_id, total, lat, lng, address)
               VALUES ($1,$2,$3,$4,$5,$6) RETURNING *""",
            user["id"], body.restaurant_id, total, lat, lng, body.address)
        await conn.executemany(
            "INSERT INTO order_items(order_id, menu_item_id, name, unit_price, quantity) VALUES ($1,$2,$3,$4,$5)",
            [(row["id"], i.menu_item_id, menu_rows[i.menu_item_id]["name"], menu_rows[i.menu_item_id]["price"], i.quantity)
             for i in body.items])
        await conn.execute(
            "INSERT INTO order_events(order_id, from_status, to_status, actor, reason) VALUES ($1,NULL,'PLACED',$2,'order placed')",
            row["id"], f"customer:{user['id']}")
        items = await conn.fetch("SELECT * FROM order_items WHERE order_id=$1 ORDER BY id", row["id"])
        response = jsonable_encoder(service.order_json(row, items))
        await conn.execute(
            "UPDATE idempotency_keys SET response=$3, status_code=201 WHERE user_id=$1 AND key=$2",
            user["id"], idempotency_key, response)
    await live.refresh_meta(pool, cache, row["id"])
    return JSONResponse(response, status_code=201)


@router.get("/api/orders")
async def list_orders(request: Request, user: dict = Depends(current_user), active: bool = False):
    column = {"customer": "customer_id", "restaurant": "restaurant_id", "rider": "rider_id"}.get(user["role"])
    where = f"WHERE {column} = $1" if column else "WHERE $1::bigint IS NOT NULL"
    if active:
        where += " AND status NOT IN ('DELIVERED','CANCELLED')"
    rows = await request.app.state.pool.fetch(
        f"SELECT * FROM orders {where} ORDER BY id DESC LIMIT 100", user["id"])
    return {"orders": [service.order_json(r) for r in rows]}


@router.get("/api/orders/{order_id}")
async def get_order(order_id: int, request: Request, user: dict = Depends(current_user)):
    async with request.app.state.pool.acquire() as conn:
        order = await service.load_order(conn, order_id, user)
        order["timeline"] = await service.timeline(conn, order_id)
    return order


@router.post("/api/orders/{order_id}/status")
async def change_status(order_id: int, body: StatusIn, request: Request, user: dict = Depends(current_user)):
    return await service.apply_transition(request.app.state.pool, request.app.state.redis,
                                          order_id, user, body.status, body.reason)
