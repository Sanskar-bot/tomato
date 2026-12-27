import asyncpg
from asyncpg.exceptions import _base as asyncpg_base
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def error(request, status, code, message, details=None):
    body = {"code": code, "message": message, "details": details,
            "request_id": getattr(request.state, "request_id", None)}
    return JSONResponse({"error": jsonable_encoder(body)}, status_code=status)


def install(app):
    @app.exception_handler(AppError)
    async def app_error(request, exc: AppError):
        return error(request, exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # Only type/loc/msg: the raw input can hold NaN, which JSON cannot encode.
        details = [{"type": e.get("type"), "loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        return error(request, 422, "VALIDATION_ERROR", "Check the request fields.", details)

    async def bad_value(request, exc):
        # Values Postgres or the driver cannot store (huge ids, NUL bytes) are the caller's mistake.
        return error(request, 422, "INVALID_VALUE", "A value in the request is out of range or not allowed.")

    # Two different classes: server-side asyncpg.DataError and the driver-side DataError.
    app.add_exception_handler(asyncpg.DataError, bad_value)
    app.add_exception_handler(asyncpg_base.DataError, bad_value)

    @app.exception_handler(HTTPException)
    async def http(request, exc):
        return error(request, exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail))
