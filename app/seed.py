"""Demo accounts and menus. Runs at startup in demo mode and is safe to run again."""
import random

from app import config
from app.auth.security import hash_password

DEMO_PASSWORD = "tomato-demo"

RESTAURANTS = [
    # (email, name, lat offset, lng offset, menu)
    ("demo-restaurant@tomato.live", "Ember & Rice", 0.006, -0.004,
     [("Smoky tomato biryani", 249), ("Charred paneer bowl", 219), ("Mint lime soda", 69)]),
    ("bot-kitchen-1@tomato.live", "Leaf Bowl (auto kitchen)", -0.012, 0.010,
     [("Green goddess salad", 199), ("Millet khichdi", 179), ("Buttermilk", 49)]),
    ("bot-kitchen-2@tomato.live", "Mustard Tiffin (auto kitchen)", 0.015, 0.014,
     [("Masala dosa", 129), ("Idli plate", 99), ("Filter coffee", 45)]),
]


async def _user(conn, email, role, name, lat=None, lng=None, capacity=None):
    await conn.execute(
        """INSERT INTO users(email, role, name, password_hash, lat, lng, capacity)
           VALUES ($1,$2,$3,$4,$5,$6,$7)
           ON CONFLICT (email) WHERE email IS NOT NULL DO NOTHING""",
        email, role, name, hash_password(DEMO_PASSWORD), lat, lng, capacity)
    return await conn.fetchval("SELECT id FROM users WHERE email = $1", email)


async def seed_demo(conn):
    if await conn.fetchval("SELECT 1 FROM users WHERE email = 'demo-admin@tomato.live'"):
        return
    lat0, lng0 = config.DEMO_CITY_LAT, config.DEMO_CITY_LNG
    await _user(conn, "demo-customer@tomato.live", "customer", "Asha (demo customer)", lat0 - 0.008, lng0 + 0.006)
    await _user(conn, "demo-rider@tomato.live", "rider", "Ravi (demo rider)", capacity=2)
    await _user(conn, "demo-admin@tomato.live", "admin", "Ops (demo admin)")
    for email, name, dlat, dlng, menu in RESTAURANTS:
        rid = await _user(conn, email, "restaurant", name, lat0 + dlat, lng0 + dlng)
        for item, price in menu:
            await conn.execute(
                "INSERT INTO menu_items(restaurant_id, name, price) VALUES ($1,$2,$3)", rid, item, price)
    rng = random.Random(7)
    for i in range(1, config.DEMO_BOT_RIDERS + 1):
        await _user(conn, f"bot-rider-{i}@tomato.live", "rider", f"Bot rider {i}",
                    lat0 + rng.uniform(-0.02, 0.02), lng0 + rng.uniform(-0.02, 0.02), capacity=2)
