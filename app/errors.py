"""
Error handling: every error leaves the API in the SAME JSON shape.

    {
      "error": {
        "code": "OBLIGATION_NOT_FOUND",
        "message": "Obligation 42 not found",
        "details": null
      }
    }

The mobile app can check `code` (stable) instead of parsing `message` (human text).
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)


class AppError(Exception):
    """Base class for errors we expect and want to show to the client."""

    status_code = 400
    code = "BAD_REQUEST"

    def __init__(self, message: str, details: dict | None = None):
        self.message = message
        self.details = details
        super().__init__(message)


class NotFound(AppError):
    status_code = 404
    code = "NOT_FOUND"


class Conflict(AppError):
    # 409 = the request is valid, but clashes with current data
    # (duplicate item, already deleted, limit reached).
    status_code = 409
    code = "CONFLICT"


class Unauthorized(AppError):
    status_code = 401
    code = "UNAUTHORIZED"


def _body(code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details}}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError):
        # Pydantic found bad input. Return 422 with WHICH field is wrong and WHY.
        details = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "problem": e["msg"]}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content=_body("VALIDATION_ERROR", "Some fields are invalid", details))

    @app.exception_handler(Exception)
    async def handle_unexpected(_: Request, exc: Exception):
        # A bug or an outage. Log the full error for us (Sentry in production),
        # but never leak stack traces to the client.
        log.exception("Unhandled error: %s", exc)
        return JSONResponse(status_code=500, content=_body("INTERNAL_ERROR", "Something went wrong. Please try again."))
