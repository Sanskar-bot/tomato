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
        return error(request, 422, "VALIDATION_ERROR", "Check the request fields.", exc.errors())

    @app.exception_handler(HTTPException)
    async def http(request, exc):
        return error(request, exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail))
