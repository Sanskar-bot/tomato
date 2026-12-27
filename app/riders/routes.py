from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth.security import current_user
from app.dispatch import service as dispatch
from app.errors import AppError
from app.tracking import live

router = APIRouter(prefix="/api/riders", tags=["riders"])


class LocationIn(BaseModel):
    lat: float = Field(ge=-85, le=85, examples=[12.97])  # Redis GEO rejects the poles
    lng: float = Field(ge=-180, le=180, examples=[77.59])
    heading: float | None = Field(default=None, ge=0, le=360)


def check_self(user: dict, rider_id: int, allow_admin=True):
    if user["role"] == "admin" and allow_admin:
        return
    if user["role"] != "rider" or user["id"] != rider_id:
        raise AppError(403, "FORBIDDEN", "You can only act as your own rider account.")


@router.post("/{rider_id}/location")
async def location(rider_id: int, body: LocationIn, request: Request, user: dict = Depends(current_user)):
    """Send every 5 s. Writes only to Redis (GEOADD + last-seen), never Postgres."""
    check_self(user, rider_id, allow_admin=False)
    return await live.record_ping(request.app.state.redis, rider_id, body.lat, body.lng, body.heading)


@router.get("/{rider_id}/offers")
async def offers(rider_id: int, request: Request, user: dict = Depends(current_user)):
    check_self(user, rider_id)
    rows = await request.app.state.pool.fetch(
        """SELECT f.id, f.order_id, f.expires_at, f.distance_m, o.total, o.lat, o.lng,
                  r.name AS restaurant_name, r.lat AS rlat, r.lng AS rlng
           FROM offers f JOIN orders o ON o.id=f.order_id JOIN users r ON r.id=o.restaurant_id
           WHERE f.rider_id=$1 AND f.status='pending' AND f.expires_at > now() ORDER BY f.id""", rider_id)
    return {"offers": [{
        "offer_id": r["id"], "order_id": r["order_id"], "expires_at": r["expires_at"],
        "distance_m": r["distance_m"], "total": float(r["total"]),
        "restaurant": {"name": r["restaurant_name"], "lat": r["rlat"], "lng": r["rlng"]},
        "customer": {"lat": r["lat"], "lng": r["lng"]}} for r in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept(rider_id: int, offer_id: int, request: Request, user: dict = Depends(current_user)):
    check_self(user, rider_id, allow_admin=False)
    return await dispatch.accept_offer(request.app.state.pool, request.app.state.redis, rider_id, offer_id)


@router.post("/{rider_id}/offers/{offer_id}/decline")
async def decline(rider_id: int, offer_id: int, request: Request, user: dict = Depends(current_user)):
    check_self(user, rider_id, allow_admin=False)
    return await dispatch.decline_offer(request.app.state.pool, request.app.state.redis, rider_id, offer_id)
