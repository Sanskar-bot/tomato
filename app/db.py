import json
from pathlib import Path

import asyncpg
import redis.asyncio as redis

from app import config

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


async def _init(conn):
    # JSONB columns come back as Python dicts instead of strings.
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect():
    pool = await asyncpg.create_pool(config.DATABASE_URL, min_size=2, max_size=20, init=_init)
    # A blocking pool caps connections (Render free Key Value allows 50); callers wait instead of failing.
    redis_pool = redis.BlockingConnectionPool.from_url(
        config.REDIS_URL, max_connections=config.REDIS_MAX_CONNECTIONS, timeout=20, decode_responses=True)
    cache = redis.Redis(connection_pool=redis_pool)
    return pool, cache


async def migrate(pool):
    async with pool.acquire() as conn, conn.transaction():
        # Web and worker start together; the lock lets only one create tables at a time.
        await conn.execute("SELECT pg_advisory_xact_lock(1)")
        await conn.execute(SCHEMA)
        if config.DEMO_MODE:
            from app.seed import seed_demo
            await seed_demo(conn)
