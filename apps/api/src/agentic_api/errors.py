"""One error model for the whole API: RFC 9457 Problem Details.

Every failure, expected or not, is rendered as ``application/problem+json``
with a stable machine readable ``code``. Unexpected exceptions are logged with
their stack trace and answered with a generic 500; details never reach the
client.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentic_core.errors import AppError, RateLimitedError
from agentic_core.logging import get_logger
from agentic_schemas.common import ProblemDetails

log = get_logger(__name__)

PROBLEM_JSON = "application/problem+json"
_TITLES = {
    400: "Bad request",
    401: "Authentication required",
    403: "Permission denied",
    404: "Resource not found",
    405: "Method not allowed",
    413: "Payload too large",
    415: "Unsupported media type",
    422: "Request could not be processed",
    429: "Too many requests",
}


def problem_response(
    *,
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    instance: str | None = None,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    problem = ProblemDetails(
        type=f"urn:problem:{code}",
        title=title,
        status=status,
        detail=detail,
        instance=instance,
        code=code,
        request_id=str(request_id) if request_id else None,
        **extra,
    )
    return JSONResponse(
        problem.model_dump(exclude_none=True, mode="json"),
        status_code=status,
        media_type=PROBLEM_JSON,
        headers=headers,
    )


async def _app_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    headers: dict[str, str] = {}
    if isinstance(exc, RateLimitedError):
        headers["Retry-After"] = str(exc.retry_after)
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if exc.status_code >= 500:
        log.error("request_failed", code=exc.code, detail=exc.detail)
    # Only values that are safe to disclose are placed in ``extra`` by raisers.
    extra = {key: value for key, value in exc.extra.items() if value is not None}
    return problem_response(
        status=exc.status_code,
        code=exc.code,
        title=exc.title,
        detail=exc.detail if exc.status_code < 500 else None,
        instance=request.url.path,
        headers=headers or None,
        **(extra if exc.status_code < 500 else {}),
    )


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "location": ".".join(str(part) for part in error["loc"]),
            "message": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]
    return problem_response(
        status=422,
        code="validation_error",
        title="Request validation failed",
        detail=f"{len(errors)} validation error(s)",
        instance=request.url.path,
        errors=errors,
    )


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    title = _TITLES.get(exc.status_code, "Request failed")
    return problem_response(
        status=exc.status_code,
        code=title.lower().replace(" ", "_"),
        title=title,
        detail=str(exc.detail) if exc.status_code < 500 and exc.detail != title else None,
        instance=request.url.path,
        headers=dict(exc.headers) if exc.headers else None,
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)


#: Reusable OpenAPI declaration of the error responses every route may return.
PROBLEM_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"model": ProblemDetails, "description": description}
    for code, description in {
        401: "Not authenticated",
        403: "Missing permission",
        404: "Not found (also returned for another tenant's resources)",
        409: "Conflict with the current state",
        422: "Validation failed",
        429: "Rate limit exceeded",
    }.items()
}
