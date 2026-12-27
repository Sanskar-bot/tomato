"""The dispatch worker: its own process, never inside an HTTP request.

Loop: expire due offers -> dispatch due orders (oldest first) -> every 5 s run the sweeper."""
import asyncio
import logging
import time

from app import config, db
from app.dispatch import service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("tomato.worker")


async def tick(pool, cache) -> int:
    await service.expire_due_offers(pool, cache)
    due = sorted(await service.claim_due(cache, service.QUEUE, 60))  # lower id = older order first
    for i in range(0, len(due), 10):
        results = await asyncio.gather(*(service.dispatch_order(pool, cache, oid) for oid in due[i:i + 10]),
                                       return_exceptions=True)
        for oid, res in zip(due[i:i + 10], results):
            if isinstance(res, Exception):
                log.error("dispatch failed order=%s: %r", oid, res)
                await service.enqueue(cache, oid, 2.0)  # never drop an order
    return len(due)


async def main():
    pool, cache = await db.connect()
    await db.migrate(pool)
    await service.sweep(pool, cache)  # restart recovery
    if config.DEMO_MODE:
        from app.demo import bots
        asyncio.create_task(bots.run(pool, cache))
    log.info("worker started")
    last_sweep = time.time()
    while True:
        busy = 0
        try:
            busy = await tick(pool, cache)
            if time.time() - last_sweep >= 5:
                await service.sweep(pool, cache)
                last_sweep = time.time()
            await cache.set("worker:alive", str(time.time()), ex=15)
        except Exception:
            log.exception("worker tick failed")
            await asyncio.sleep(1)
        await asyncio.sleep(0.05 if busy else 0.25)


if __name__ == "__main__":
    asyncio.run(main())
