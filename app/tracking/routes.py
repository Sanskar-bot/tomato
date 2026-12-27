"""Live tracking over Server-Sent Events.

The browser's EventSource cannot send an Authorization header, so the client first asks
for a short-lived stream token that only opens the stream for one order."""
import asyncio
import json
import time

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from app import config
from app.auth.security import current_user, decode_token, make_token
from app.errors import AppError
from app.orders import service
from app.tracking import hub as hub_module
from app.tracking import live

router = APIRouter(tags=["tracking"])


@router.post("/api/orders/{order_id}/stream-token")
async def stream_token(order_id: int, request: Request, user: dict = Depends(current_user)):
    async with request.app.state.pool.acquire() as conn:
        await service.load_order(conn, order_id, user, with_items=False)  # ownership check
    token = make_token(user["id"], user["role"], minutes=config.TRACKING_TOKEN_MINUTES,
                       scope="track", oid=order_id)
    return {"token": token, "expires_in": config.TRACKING_TOKEN_MINUTES * 60}


async def snapshot(pool, cache, order_id: int) -> dict:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM orders WHERE id=$1", order_id)
        items = await conn.fetch("SELECT * FROM order_items WHERE order_id=$1 ORDER BY id", order_id)
        restaurant = await conn.fetchrow("SELECT id, name, lat, lng FROM users WHERE id=$1", row["restaurant_id"])
        events = await service.timeline(conn, order_id)
    rider = await live.rider_position(cache, row["rider_id"])
    return jsonable_encoder({
        "order": service.order_json(row, items), "timeline": events,
        "restaurant": dict(restaurant), "customer": {"lat": row["lat"], "lng": row["lng"]},
        "rider": rider, "eta": await live.compute_eta(pool, cache, order_id),
    })


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.get("/api/orders/{order_id}/track")
async def track(order_id: int, request: Request, token: str | None = None):
    """SSE stream. Events: snapshot, status, rider_assigned, location, eta, heartbeat.
    Auth: ?token=<stream token> or an Authorization bearer header."""
    pool, cache = request.app.state.pool, request.app.state.redis
    if token:
        claims = decode_token(token)
        if claims.get("scope") != "track" or claims.get("oid") != order_id:
            raise AppError(403, "FORBIDDEN", "This stream token is for a different order.")
    else:
        user = await current_user(request)
        async with pool.acquire() as conn:
            await service.load_order(conn, order_id, user, with_items=False)

    hub = request.app.state.hub

    async def stream():
        queue = hub.join(order_id)  # join BEFORE loading the snapshot so no event is missed
        try:
            yield "retry: 3000\n\n"
            yield sse("snapshot", await snapshot(pool, cache, order_id))
            while not await request.is_disconnected():
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=config.SSE_HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield sse("heartbeat", {"at": time.time()})
                    continue
                if payload["event"] == hub_module.RESYNC["event"]:
                    yield sse("snapshot", await snapshot(pool, cache, order_id))
                else:
                    yield sse(payload["event"], payload["data"])
        finally:
            hub.leave(order_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
