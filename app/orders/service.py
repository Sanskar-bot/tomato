"""The order state machine. Every status change in the system goes through apply_transition."""
import json
import logging

from redis.exceptions import RedisError

from app import config

from app.errors import AppError
from app.tracking import live

# (from, to) -> roles allowed to make that move. Anything not listed is rejected with 409.
TRANSITIONS = {
    ("PLACED", "ACCEPTED"): {"restaurant", "admin"},
    ("ACCEPTED", "READY"): {"restaurant", "admin"},
    ("READY", "PICKED_UP"): {"rider", "admin"},
    ("PICKED_UP", "DELIVERED"): {"rider", "admin"},
    # Cancellation: customer while PLACED, restaurant before READY, admin before PICKED_UP.
    ("PLACED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("ACCEPTED", "CANCELLED"): {"restaurant", "admin"},
    ("READY", "CANCELLED"): {"admin"},
}
log = logging.getLogger("tomato.orders")
STATUSES = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


def order_json(row, items=None) -> dict:
    out = {
        "id": row["id"], "status": row["status"], "total": float(row["total"]),
        "customer_id": row["customer_id"], "restaurant_id": row["restaurant_id"],
        "rider_id": row["rider_id"], "paid": row["paid_at"] is not None,
        "paid_at": row["paid_at"], "ready_at": row["ready_at"], "accepted_at": row["accepted_at"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "lat": row["lat"], "lng": row["lng"], "address": row["address"], "version": row["version"],
    }
    if items is not None:
        out["items"] = [{"menu_item_id": i["menu_item_id"], "name": i["name"],
                         "unit_price": float(i["unit_price"]), "quantity": i["quantity"]} for i in items]
    return out


def check_can_view(user: dict, order) -> None:
    role, uid = user["role"], user["id"]
    allowed = (role == "admin"
               or (role == "customer" and order["customer_id"] == uid)
               or (role == "restaurant" and order["restaurant_id"] == uid)
               or (role == "rider" and order["rider_id"] == uid))
    if not allowed:
        raise AppError(403, "FORBIDDEN", "This order belongs to someone else.")


async def load_order(conn, order_id: int, user: dict, with_items=True) -> dict:
    row = await conn.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if not row:
        raise AppError(404, "ORDER_NOT_FOUND", f"No order with id {order_id}.")
    if user["role"] == "rider" and row["rider_id"] != user["id"]:
        # A rider may also look at an order they hold a pending offer for.
        has_offer = await conn.fetchval(
            "SELECT 1 FROM offers WHERE order_id=$1 AND rider_id=$2 AND status='pending'", order_id, user["id"])
        if not has_offer:
            check_can_view(user, row)
    else:
        check_can_view(user, row)
    items = await conn.fetch("SELECT * FROM order_items WHERE order_id = $1 ORDER BY id", order_id) if with_items else None
    return order_json(row, items)


async def timeline(conn, order_id: int) -> list[dict]:
    rows = await conn.fetch(
        "SELECT from_status, to_status, actor, reason, at FROM order_events WHERE order_id=$1 ORDER BY id", order_id)
    return [dict(r) for r in rows]


async def apply_transition(pool, cache, order_id: int, user: dict, to_status: str, reason: str | None = None) -> dict:
    to_status = to_status.upper()
    if to_status not in STATUSES:
        raise AppError(422, "UNKNOWN_STATUS", f"Status must be one of {', '.join(STATUSES)}.")
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
        if not row:
            raise AppError(404, "ORDER_NOT_FOUND", f"No order with id {order_id}.")
        check_can_view(user, row)
        if user.get("demo") and user["role"] == "admin":
            # The public demo admin may only touch orders at demo restaurants.
            rest_email = await conn.fetchval("SELECT coalesce(email, '') FROM users WHERE id=$1", row["restaurant_id"])
            if not rest_email.endswith(config.DEMO_EMAIL_DOMAIN):
                raise AppError(403, "DEMO_ADMIN_LIMITED", "The demo admin can only change demo restaurant orders.")
        current = row["status"]
        roles = TRANSITIONS.get((current, to_status))
        if not roles or user["role"] not in roles:
            raise AppError(409, "INVALID_TRANSITION",
                           f"A {user['role']} cannot move an order from {current} to {to_status}.",
                           {"from": current, "to": to_status, "role": user["role"]})
        if to_status == "ACCEPTED" and row["paid_at"] is None:
            raise AppError(409, "PAYMENT_REQUIRED", "The order is not paid yet. Wait for the payment to arrive.")
        if to_status in ("PICKED_UP", "DELIVERED") and row["rider_id"] is None:
            raise AppError(409, "NO_RIDER_ASSIGNED", "No rider has accepted this order yet.")
        updated = await conn.fetchrow(
            """UPDATE orders SET status=$2, version=version+1, updated_at=now(),
                   ready_at = CASE WHEN $2='READY' THEN now() ELSE ready_at END,
                   accepted_at = CASE WHEN $2='ACCEPTED' THEN now() ELSE accepted_at END,
                   next_dispatch_at = CASE WHEN $2='READY' THEN now() ELSE next_dispatch_at END
               WHERE id=$1 RETURNING *""", order_id, to_status)
        await conn.execute(
            "INSERT INTO order_events(order_id, from_status, to_status, actor, reason) VALUES ($1,$2,$3,$4,$5)",
            order_id, current, to_status, f"{user['role']}:{user['id']}", reason)
        if to_status == "CANCELLED":
            # Voiding pending offers gives the reserved capacity slot back to the rider.
            await conn.execute(
                "UPDATE offers SET status='void', responded_at=now() WHERE order_id=$1 AND status='pending'", order_id)
    order = order_json(updated)
    try:
        await after_status_change(pool, cache, order)
    except RedisError:
        # Already committed in Postgres; the sweeper re-queues READY orders and rebuilds rider sets.
        log.exception("redis follow-up failed after order=%s -> %s", order_id, to_status)
    return order


async def after_status_change(pool, cache, order: dict) -> None:
    """Side effects that happen after the transaction commits: Redis state and live events."""
    from app.dispatch import service as dispatch
    oid = order["id"]
    await live.refresh_meta(pool, cache, oid)
    await live.publish(cache, oid, "status", {"order_id": oid, "status": order["status"], "at": order["updated_at"]})
    if order["status"] == "READY":
        await dispatch.enqueue(cache, oid)
    if order["status"] in ("DELIVERED", "CANCELLED") and order["rider_id"]:
        await cache.srem(f"rider:{order['rider_id']}:orders", oid)
    await live.publish_eta(pool, cache, oid)


def request_hash(body: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
