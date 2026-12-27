"""Delay reasons are decided by rules from real data. The model only puts them into words."""
from datetime import datetime, timezone

from app import config


def _minutes(since) -> float:
    return (datetime.now(timezone.utc) - since).total_seconds() / 60 if since else 0.0


def delay_reason(order: dict, offers: list[dict], rider: dict | None) -> tuple[str, str]:
    status = order["status"]
    if status in ("DELIVERED", "CANCELLED"):
        return "ON_TIME", f"The order is {status.lower()}."
    if status == "PLACED" and not order["paid"]:
        return "PAYMENT_PENDING", "Payment has not been received yet, so the restaurant cannot start."
    if status in ("PLACED", "ACCEPTED"):
        waited = _minutes(order["accepted_at"] or order["created_at"])
        if waited > config.ETA_PREP_MINUTES + 5:
            return "RESTAURANT_SLOW", f"The restaurant has had the order for {waited:.0f} min and has not marked it ready."
        return "ON_TIME", "The restaurant is preparing the order within the expected time."
    if status == "READY" and order["rider_id"] is None:
        timed_out = [o for o in offers if o["status"] in ("expired", "declined")]
        if timed_out:
            return "OFFERS_TIMED_OUT", f"{len(timed_out)} rider offer(s) timed out or were declined; offering to the next rider."
        if _minutes(order["ready_at"]) > 2:
            return "NO_RIDER_AVAILABLE", f"Food has been ready for {_minutes(order['ready_at']):.0f} min and no rider is free yet."
        return "ON_TIME", "Food is ready and a rider is being found."
    if order["rider_id"] is not None and rider is None:
        return "UNKNOWN", "A rider is assigned but has not sent a location yet."
    if status == "READY" and rider and order.get("restaurant_km") is not None and order["restaurant_km"] > 3:
        return "RIDER_FAR", f"The rider is {order['restaurant_km']:.1f} km from the restaurant."
    if rider and not rider["online"]:
        return "UNKNOWN", f"The rider's last location is {rider['age_seconds']:.0f} s old."
    return "ON_TIME", "Everything is moving as expected."
