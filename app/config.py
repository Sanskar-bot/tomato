import os

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    val = os.getenv(name)
    return float(val) if val not in (None, "") else default


def _int(name: str, default: int) -> int:
    val = os.getenv(name)
    return int(val) if val not in (None, "") else default


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-jwt-secret-change-me-32chars!")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = _int("JWT_EXPIRE_MINUTES", 1440)
TRACKING_TOKEN_MINUTES = _int("TRACKING_TOKEN_MINUTES", 15)

PAYMENT_WEBHOOK_SECRET = os.getenv("PAYMENT_WEBHOOK_SECRET", "dev-only-webhook-secret-change-me!")
WEBHOOK_MAX_AGE_SECONDS = _int("WEBHOOK_MAX_AGE_SECONDS", 300)

EVAL_MODE = _bool("EVAL_MODE", False)
DEMO_MODE = _bool("DEMO_MODE", True)
ALLOW_MOCK_PAYMENT = _bool("ALLOW_MOCK_PAYMENT", DEMO_MODE)

RIDER_OFFLINE_SECONDS = _int("RIDER_OFFLINE_SECONDS", 60)
OFFER_TTL_SECONDS = _int("OFFER_TTL_SECONDS", 30)
OFFER_RETRY_COOLDOWN_SECONDS = _int("OFFER_RETRY_COOLDOWN_SECONDS", 60)
DISPATCH_SWEEP_INTERVAL_SECONDS = _float("DISPATCH_SWEEP_INTERVAL_SECONDS", 1.0)
DISPATCH_BACKOFF_BASE_SECONDS = _float("DISPATCH_BACKOFF_BASE_SECONDS", 2.0)
DISPATCH_RADII_KM = [2.0, 5.0, 10.0, 25.0, 50.0]

ETA_ROAD_FACTOR = _float("ETA_ROAD_FACTOR", 1.3)
ETA_SPEED_KMPH = _float("ETA_SPEED_KMPH", 25.0)
ETA_PREP_MINUTES = _float("ETA_PREP_MINUTES", 10.0)
SSE_HEARTBEAT_SECONDS = _float("SSE_HEARTBEAT_SECONDS", 15.0)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
SUPPORT_LLM_TIMEOUT_SECONDS = _float("SUPPORT_LLM_TIMEOUT_SECONDS", 6.0)

DISPATCH_BACKOFF_MAX_SECONDS = _float("DISPATCH_BACKOFF_MAX_SECONDS", 5.0)
ETA_PICKUP_DEFAULT_MINUTES = _float("ETA_PICKUP_DEFAULT_MINUTES", 5.0)
DEMO_CITY_LAT = _float("DEMO_CITY_LAT", 12.9716)
DEMO_CITY_LNG = _float("DEMO_CITY_LNG", 77.5946)
DEMO_BOT_RIDERS = _int("DEMO_BOT_RIDERS", 6)
RATE_LOGIN_PER_MINUTE = _int("RATE_LOGIN_PER_MINUTE", 10)
RATE_SUPPORT_PER_MINUTE = _int("RATE_SUPPORT_PER_MINUTE", 10)
# Demo accounts (seeded bots, demo logins) use this email domain. Demo riders only serve
# demo restaurants, and test riders from /api/eval/actors only serve non-demo restaurants.
DEMO_EMAIL_DOMAIN = os.getenv("DEMO_EMAIL_DOMAIN", "@tomato.live")
REDIS_MAX_CONNECTIONS = _int("REDIS_MAX_CONNECTIONS", 20)
