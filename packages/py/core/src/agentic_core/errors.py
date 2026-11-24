"""Typed exception hierarchy.

Every expected failure is an :class:`AppError` subclass carrying the data needed
to render an RFC 9457 Problem Details response. The API layer has one handler
that maps these to HTTP; libraries never import the web framework.
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class. ``code`` is a stable machine readable identifier."""

    status_code: int = 500
    code: str = "internal_error"
    title: str = "Internal server error"

    def __init__(self, detail: str | None = None, **extra: Any) -> None:
        super().__init__(detail or self.title)
        self.detail = detail or self.title
        self.extra = extra


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"
    title = "Bad request"


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"
    title = "Authentication required"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "permission_denied"
    title = "Permission denied"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    title = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    title = "Conflict"


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "payload_too_large"
    title = "Payload too large"


class UnsupportedMediaTypeError(AppError):
    status_code = 415
    code = "unsupported_media_type"
    title = "Unsupported media type"


class UnprocessableError(AppError):
    status_code = 422
    code = "unprocessable"
    title = "Request could not be processed"


class RateLimitedError(AppError):
    status_code = 429
    code = "rate_limited"
    title = "Too many requests"

    def __init__(self, detail: str | None = None, *, retry_after: int = 60) -> None:
        super().__init__(detail, retry_after=retry_after)
        self.retry_after = retry_after


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
    title = "Service unavailable"


class ConfigurationError(AppError):
    """Raised at startup or first use when configuration is unusable."""

    code = "configuration_error"
    title = "Invalid configuration"


class EgressDeniedError(PermissionDeniedError):
    code = "egress_denied"
    title = "Outbound request not allowed"
