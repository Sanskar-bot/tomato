from pathlib import Path

import asyncpg
import redis.asyncio as redis

from app import config

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


async def connect():
    pool = await asyncpg.create_pool(config.DATABASE_URL)
    cache = redis.from_url(config.REDIS_URL, decode_responses=True)
    return pool, cache


async def migrate(pool):
    async with pool.acquire() as conn, conn.transaction():
        # Web and worker start together; the lock lets only one create tables at a time.
        await conn.execute("SELECT pg_advisory_xact_lock(1)")
        await conn.execute(SCHEMA)
