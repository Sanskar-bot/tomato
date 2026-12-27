"""Passwords, JWTs and the FastAPI dependencies that check who is calling."""
import time

import bcrypt
import jwt
from fastapi import Depends, Request

from app import config
from app.errors import AppError


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_password(password: str, hashed: str | None) -> bool:
    return bool(hashed) and bcrypt.checkpw(password.encode(), hashed.encode())


def make_token(user_id: int, role: str, minutes: int | None = None, **extra) -> str:
    now = int(time.time())
    claims = {"sub": str(user_id), "role": role, "iat": now,
              "exp": now + 60 * (minutes or config.JWT_EXPIRE_MINUTES), **extra}
    return jwt.encode(claims, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
    except jwt.PyJWTError:
        raise AppError(401, "UNAUTHORIZED", "Your session is missing or expired. Log in again.")


async def current_user(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise AppError(401, "UNAUTHORIZED", "Send 'Authorization: Bearer <token>'. Log in to get a token.")
    claims = decode_token(header[7:].strip())
    if claims.get("scope"):
        # Stream tokens only open one tracking stream; they are not API tokens.
        raise AppError(401, "UNAUTHORIZED", "This token only works for the tracking stream.")
    return {"id": int(claims["sub"]), "role": claims["role"], "demo": bool(claims.get("demo"))}


def is_demo_email(email: str | None) -> bool:
    return (email or "").endswith(config.DEMO_EMAIL_DOMAIN)


def require(*roles):
    async def dependency(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise AppError(403, "FORBIDDEN", f"This action needs role: {', '.join(roles)}.")
        return user
    return dependency
