"""Payment webhook. The signature is checked over the raw request bytes, in constant time."""
import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app import config
from app.auth.security import current_user
from app.errors import AppError
from app.orders import service as orders
from app.tracking import live

router = APIRouter(prefix="/api/payments", tags=["payments"])


def sign(secret: str, timestamp: int, raw: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()


def verify(header: str | None, raw: bytes) -> None:
    parts = dict(p.split("=", 1) for p in (header or "").split(",") if "=" in p)
    try:
        timestamp = int(parts.get("t", ""))
    except ValueError:
        raise AppError(400, "INVALID_SIGNATURE", "X-Signature must look like 't=<unix>,v1=<hex>'.")
    expected = sign(config.PAYMENT_WEBHOOK_SECRET, timestamp, raw)
    if not hmac.compare_digest(expected.encode(), parts.get("v1", "").encode()):  # bytes: non-ASCII input is safe
        raise AppError(400, "INVALID_SIGNATURE", "The signature does not match the body.")
    if abs(time.time() - timestamp) > config.WEBHOOK_MAX_AGE_SECONDS:
        raise AppError(400, "STALE_TIMESTAMP", "The signature timestamp is older than 5 minutes.")


async def process(request: Request, raw: bytes, signature: str | None) -> dict:
    verify(signature, raw)
    try:
        event = json.loads(raw)
        event_id = str(event["id"])
        kind = event["type"]
        order_id = int(event["data"]["order_id"])
        amount = Decimal(str(event["data"]["amount"]))
    except (ValueError, KeyError, TypeError, InvalidOperation):
        raise AppError(422, "BAD_EVENT", "Body must be {id, type, data: {order_id, amount}}.")
    if kind != "payment.succeeded":
        return {"received": True, "ignored": True}
    pool, cache = request.app.state.pool, request.app.state.redis
    async with pool.acquire() as conn, conn.transaction():
        order = await conn.fetchrow("SELECT id, total, status, paid_at FROM orders WHERE id=$1 FOR UPDATE", order_id)
        if await conn.fetchval("SELECT 1 FROM payment_events WHERE event_id=$1", event_id):
            return {"received": True, "duplicate": True}
        if not order:
            raise AppError(404, "ORDER_NOT_FOUND", f"No order with id {order_id}.")
        if amount != Decimal(order["total"]):
            raise AppError(400, "AMOUNT_MISMATCH", f"Amount {amount} does not match the order total {order['total']}.")
        inserted = await conn.fetchval(
            "INSERT INTO payment_events(event_id, order_id, amount) VALUES ($1,$2,$3) ON CONFLICT (event_id) DO NOTHING RETURNING 1",
            event_id, order_id, amount)
        if not inserted:
            return {"received": True, "duplicate": True}
        if order["paid_at"] is None:
            await conn.execute("UPDATE orders SET paid_at=now(), version=version+1, updated_at=now() WHERE id=$1", order_id)
            await conn.execute(
                """INSERT INTO order_events(order_id, from_status, to_status, actor, reason)
                   VALUES ($1,$2,$2,'payments','payment received')""", order_id, order["status"])
    await live.publish(cache, order_id, "status", {"order_id": order_id, "status": order["status"], "paid": True})  # publish() logs, never raises
    return {"received": True, "duplicate": False}


@router.post("/webhook")
async def webhook(request: Request):
    """Header: X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>"""
    raw = await request.body()
    return await process(request, raw, request.headers.get("x-signature"))


class MockIn(BaseModel):
    order_id: int


@router.post("/mock")
async def mock_pay(body: MockIn, request: Request, user: dict = Depends(current_user)):
    """Demo payment provider. The server signs the event, so the secret never reaches the browser."""
    if not config.ALLOW_MOCK_PAYMENT:
        raise AppError(404, "NOT_FOUND", "Mock payments are turned off.")
    async with request.app.state.pool.acquire() as conn:
        order = await orders.load_order(conn, body.order_id, user, with_items=False)
    event = {"id": f"evt_mock_{uuid.uuid4().hex}", "type": "payment.succeeded",
             "data": {"order_id": order["id"], "amount": order["total"]}}
    raw = json.dumps(event).encode()
    t = int(time.time())
    result = await process(request, raw, f"t={t},v1={sign(config.PAYMENT_WEBHOOK_SECRET, t, raw)}")
    return {**result, "event_id": event["id"]}
