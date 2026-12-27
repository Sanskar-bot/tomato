import asyncio

from app import db


async def main():
    pool, cache = await db.connect()
    await db.migrate(pool)
    while True:
        # Phase 3 adds dispatch here. For now, only prove the process is alive.
        await cache.set("worker:alive", "1", ex=10)
        await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
