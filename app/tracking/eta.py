"""ETA = remaining preparation + rider to restaurant + restaurant to customer.
Legs that are already done are skipped. Distance is haversine times a road factor."""
import math
from datetime import datetime, timezone

from app import config


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> float:
    return km * config.ETA_ROAD_FACTOR / max(1.0, config.ETA_SPEED_KMPH) * 60.0


def _minutes_since(ts) -> float:
    if ts is None:
        return 0.0
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    return (datetime.now(timezone.utc) - ts).total_seconds() / 60.0


def estimate(status: str, restaurant: tuple | None, customer: tuple | None,
             rider: tuple | None = None, accepted_at=None) -> dict | None:
    """Points are (lat, lng) tuples or None. Returns None when there is nothing to estimate."""
    if status == "CANCELLED":
        return None
    if status == "DELIVERED":
        return {"min_minutes": 0, "max_minutes": 0, "text": "Delivered", "legs": {}}
    legs = {}
    if status == "PLACED":
        legs["prep"] = config.ETA_PREP_MINUTES
    elif status == "ACCEPTED":
        legs["prep"] = max(0.0, config.ETA_PREP_MINUTES - _minutes_since(accepted_at))
    if status in ("PLACED", "ACCEPTED", "READY"):
        if rider and restaurant:
            legs["rider_to_restaurant"] = travel_minutes(haversine_km(*rider, *restaurant))
        else:
            legs["rider_to_restaurant"] = config.ETA_PICKUP_DEFAULT_MINUTES  # no rider yet: configured guess
        if restaurant and customer:
            legs["restaurant_to_customer"] = travel_minutes(haversine_km(*restaurant, *customer))
    elif status == "PICKED_UP":
        start = rider or restaurant
        if start and customer:
            legs["rider_to_customer"] = travel_minutes(haversine_km(*start, *customer))
    if not legs:
        return None
    total = sum(legs.values())
    low = max(1, round(total))
    high = low + max(2, round(total * 0.2))
    return {"min_minutes": low, "max_minutes": high, "text": f"{low} to {high} min",
            "legs": {k: round(v, 1) for k, v in legs.items()}}
