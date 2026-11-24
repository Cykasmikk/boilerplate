"""ASGI middleware: request correlation, security headers, body size limits.

Written as plain ASGI callables (not ``BaseHTTPMiddleware``) so streaming
responses such as SSE pass through untouched and context variables set here
are visible to the route.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

import structlog

from agentic_core.ids import uuid7
from agentic_core.logging import get_logger
from agentic_core.settings import Settings

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

log = get_logger("agentic_api.access")

REQUEST_ID_HEADER = b"x-request-id"
_SAFE_REQUEST_ID = re.compile(rb"^[A-Za-z0-9._-]{8,64}$")
_QUIET_PATHS = ("/healthz", "/readyz")
_DOCS_PATHS = ("/api/docs", "/api/redoc")

API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return bytes(value)
    return None


class RequestContextMiddleware:
    """Assign a request id, bind it to the log context and write the access log."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = _header(scope, REQUEST_ID_HEADER)
        # Only echo ids that are plainly safe to put in logs and headers.
        request_id = (
            incoming.decode() if incoming and _SAFE_REQUEST_ID.match(incoming) else uuid7().hex
        )
        status = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                message.setdefault("headers", []).append((REQUEST_ID_HEADER, request_id.encode()))
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, send_wrapper)
            finally:
                path = scope.get("path", "")
                if path not in _QUIET_PATHS:
                    log.info(
                        "request",
                        method=scope.get("method"),
                        path=path,
                        status=status,
                        duration_ms=round((time.perf_counter() - started) * 1000, 1),
                    )


class SecurityHeadersMiddleware:
    """Defence in depth headers on every response (OWASP Secure Headers)."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self._headers: list[tuple[bytes, bytes]] = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"cross-origin-resource-policy", b"same-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
        ]
        if settings.cookies_secure:
            self._headers.append(
                (b"strict-transport-security", b"max-age=63072000; includeSubDomains")
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_docs = str(scope.get("path", "")).startswith(_DOCS_PATHS)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = message.setdefault("headers", [])
                present = {key.lower() for key, _ in headers}
                extra = list(self._headers)
                if not is_docs:
                    # The interactive docs load scripts; everything else is JSON only.
                    extra.append((b"content-security-policy", API_CSP.encode()))
                # API responses are per user; never let a shared cache keep them.
                extra.append((b"cache-control", b"no-store"))
                headers.extend((key, value) for key, value in extra if key not in present)
            await send(message)

        await self.app(scope, receive, send_wrapper)


class BodySizeLimitMiddleware:
    """Reject request bodies above a limit, before they are buffered.

    Checks ``Content-Length`` up front and counts streamed bytes for chunked
    uploads, so a client cannot exhaust memory by lying about the size.
    """

    def __init__(self, app: ASGIApp, *, default_limit: int, upload_limit: int) -> None:
        self.app = app
        self._default_limit = default_limit
        # Multipart framing adds a little on top of the file itself.
        self._upload_limit = upload_limit + 64 * 1024

    def _limit(self, scope: Scope) -> int:
        is_upload = scope.get("method") == "POST" and str(scope.get("path", "")).endswith(
            "/documents"
        )
        return self._upload_limit if is_upload else self._default_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self._limit(scope)
        declared = _header(scope, b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._reject(send)
            return
        received = 0
        response_started = False
        rejected = False

        async def receive_wrapper() -> Message:
            nonlocal received, rejected
            if rejected:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Answer 413 ourselves and make the application stop reading.
                    rejected = True
                    if not response_started:
                        await self._reject(send)
                    return {"type": "http.disconnect"}
            return message

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if rejected:
                return  # the application's own response is discarded
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await self.app(scope, receive_wrapper, send_wrapper)

    @staticmethod
    async def _reject(send: Send) -> None:
        body = (
            b'{"type":"urn:problem:payload_too_large","title":"Payload too large",'
            b'"status":413,"code":"payload_too_large"}'
        )
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/problem+json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class UnhandledErrorMiddleware:
    """Turn any exception that escaped the routes into a generic 500.

    It sits inside the other middleware, so the response still gets the request
    id and security headers. The stack trace goes to the log, never to the client.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            path = str(scope.get("path", ""))
            log.exception("unhandled_exception", path=path, error_type=type(exc).__name__)
            if response_started:
                raise  # too late to change the response; let the server close it
            request_id = structlog.contextvars.get_contextvars().get("request_id")
            body = json.dumps(
                {
                    "type": "urn:problem:internal_error",
                    "title": "Internal server error",
                    "status": 500,
                    "instance": path,
                    "code": "internal_error",
                    "request_id": request_id,
                }
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/problem+json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
