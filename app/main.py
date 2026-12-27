import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app import db, errors
from app.auth.routes import router as auth_router
from app.eval.routes import router as eval_router
from app.ops.routes import router as ops_router
from app.orders.routes import router as orders_router
from app.payments.routes import router as payments_router
from app.riders.routes import router as riders_router
from app.support.routes import router as support_router
from app.tracking.hub import Hub
from app.tracking.routes import router as tracking_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("tomato")
WEB = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app):
    app.state.pool, app.state.redis = await db.connect()
    await db.migrate(app.state.pool)
    app.state.hub = Hub(app.state.redis)
    hub_task = asyncio.create_task(app.state.hub.run())
    yield
    hub_task.cancel()
    await app.state.pool.close()
    await app.state.redis.aclose(close_connection_pool=True)


app = FastAPI(title="Tomato Live", version="1.0",
              description="Order dispatch and live tracking. Know where your food is, and why.",
              lifespan=lifespan)
errors.install(app)
for r in (auth_router, orders_router, tracking_router, riders_router, payments_router,
          support_router, eval_router, ops_router):
    app.include_router(r)


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    try:
        response = await call_next(request)
    except Exception:
        log.exception("request_id=%s failed", request.state.request_id)
        response = errors.error(request, 500, "INTERNAL", "Something broke on our side. Please retry.")
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path != "/health":
        log.info("request_id=%s %s %s %s", request.state.request_id,
                 request.method, request.url.path, response.status_code)
    return response


@app.get("/health", tags=["ops"])
async def health(request: Request):
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
        worker = bool(await request.app.state.redis.get("worker:alive"))
    except Exception:
        log.exception("health check failed")
        return errors.error(request, 503, "UNHEALTHY", "Database or Redis is unreachable.")
    return {"status": "ok", "worker": worker}


if WEB.exists():
    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
