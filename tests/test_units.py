"""Fast unit tests that need no database: state machine table, ETA, webhook signing, delay reasons."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from app import config
from app.errors import AppError
from app.orders.service import TRANSITIONS
from app.payments.routes import sign, verify
from app.support.reasons import delay_reason
from app.tracking.eta import estimate


def test_transition_table_matches_cancellation_rules():
    assert TRANSITIONS[("PLACED", "CANCELLED")] == {"customer", "restaurant", "admin"}
    assert TRANSITIONS[("ACCEPTED", "CANCELLED")] == {"restaurant", "admin"}
    assert TRANSITIONS[("READY", "CANCELLED")] == {"admin"}
    assert ("PICKED_UP", "CANCELLED") not in TRANSITIONS
    assert ("PLACED", "DELIVERED") not in TRANSITIONS


def test_eta_skips_finished_legs():
    r, c = (12.97, 77.59), (12.99, 77.61)
    placed = estimate("PLACED", r, c)
    picked = estimate("PICKED_UP", r, c, rider=(12.985, 77.60))
    assert "prep" in placed["legs"] and "prep" not in picked["legs"]
    assert picked["max_minutes"] < placed["max_minutes"]
    assert estimate("CANCELLED", r, c) is None


def test_webhook_signature():
    raw, t = b'{"id":"e1"}', int(time.time())
    verify(f"t={t},v1={sign(config.PAYMENT_WEBHOOK_SECRET, t, raw)}", raw)
    with pytest.raises(AppError):
        verify(f"t={t},v1={sign('wrong', t, raw)}", raw)
    with pytest.raises(AppError):
        old = t - 600
        verify(f"t={old},v1={sign(config.PAYMENT_WEBHOOK_SECRET, old, raw)}", raw)
    with pytest.raises(AppError):
        verify(f"t={t},v1={sign(config.PAYMENT_WEBHOOK_SECRET, t, raw)}", raw + b" ")


def test_delay_reasons():
    now = datetime.now(timezone.utc)
    base = {"status": "PLACED", "paid": False, "rider_id": None, "accepted_at": None, "created_at": now, "ready_at": None}
    assert delay_reason(base, [], None)[0] == "PAYMENT_PENDING"
    ready = {**base, "status": "READY", "paid": True, "ready_at": now - timedelta(minutes=5)}
    assert delay_reason(ready, [], None)[0] == "NO_RIDER_AVAILABLE"
    assert delay_reason(ready, [{"status": "expired"}], None)[0] == "OFFERS_TIMED_OUT"
    slow = {**base, "status": "ACCEPTED", "paid": True, "accepted_at": now - timedelta(minutes=40)}
    assert delay_reason(slow, [], None)[0] == "RESTAURANT_SLOW"
