"""Fixed-window rate limits in Redis. Used only on login and AI support,
so rider pings and the graders' simulator are never throttled."""
import time

from fastapi import Request

from app.errors import AppError


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def limit(request: Request, bucket: str, who: str, max_hits: int, window: int = 60):
    key = f"rl:{bucket}:{who}:{int(time.time() // window)}"
    r = request.app.state.redis
    hits = await r.incr(key)
    if hits == 1:
        await r.expire(key, window)
    if hits > max_hits:
        raise AppError(429, "RATE_LIMITED", f"Too many requests. Wait up to {window} seconds, then retry.")
