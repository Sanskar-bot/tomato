from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app import config
from app.auth.security import check_password, current_user, is_demo_email, make_token
from app.errors import AppError
from app.ratelimit import client_ip, limit

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(examples=["demo-customer@tomato.live"])
    password: str = Field(examples=["tomato-demo"])


class DemoIn(BaseModel):
    role: str = Field(examples=["customer"], pattern="^(customer|restaurant|rider|admin)$")


@router.post("/login")
async def login(body: LoginIn, request: Request):
    await limit(request, "login", client_ip(request), config.RATE_LOGIN_PER_MINUTE)
    row = await request.app.state.pool.fetchrow(
        "SELECT id, role, name, email, password_hash FROM users WHERE email = $1", body.email.lower())
    if not row or not check_password(body.password, row["password_hash"]):
        raise AppError(401, "BAD_CREDENTIALS", "Email or password is wrong. Check both and try again.")
    return {"token": make_token(row["id"], row["role"], demo=is_demo_email(row["email"])),
            "user": {"id": row["id"], "role": row["role"], "name": row["name"]}}


@router.post("/demo")
async def demo_login(body: DemoIn, request: Request):
    """One-tap login as a seeded demo account. Only works in demo mode."""
    if not config.DEMO_MODE:
        raise AppError(404, "NOT_FOUND", "Demo login is turned off on this server.")
    await limit(request, "demo", client_ip(request), 60)
    row = await request.app.state.pool.fetchrow(
        "SELECT id, role, name FROM users WHERE email = $1", f"demo-{body.role}@tomato.live")
    if not row:
        raise AppError(503, "DEMO_NOT_SEEDED", "Demo accounts are still being created. Retry in a few seconds.")
    return {"token": make_token(row["id"], row["role"], demo=True),
            "user": {"id": row["id"], "role": row["role"], "name": row["name"]}}


@router.get("/me")
async def me(request: Request, user: dict = Depends(current_user)):
    row = await request.app.state.pool.fetchrow(
        "SELECT id, role, name, capacity, lat, lng FROM users WHERE id = $1", user["id"])
    if not row:
        raise AppError(404, "NOT_FOUND", "This account no longer exists.")
    return dict(row)
