import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app import db, errors

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("tomato")


@asynccontextmanager
async def lifespan(app):
    app.state.pool, app.state.redis = await db.connect()
    await db.migrate(app.state.pool)
    yield
    await app.state.pool.close()
    await app.state.redis.aclose()


app = FastAPI(title="Tomato Live", lifespan=lifespan)
errors.install(app)


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex
    try:
        response = await call_next(request)
    except Exception:
        log.exception("request_id=%s failed", request.state.request_id)
        response = errors.error(request, 500, "INTERNAL", "Something broke. Please retry.")
    response.headers["X-Request-ID"] = request.state.request_id
    log.info("request_id=%s %s %s %s", request.state.request_id,
             request.method, request.url.path, response.status_code)
    return response


@app.get("/health")
async def health(request: Request):
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
    except Exception:
        log.exception("health check failed")
        return errors.error(request, 503, "UNHEALTHY", "Database or Redis is unreachable.")
    return {"status": "ok"}
