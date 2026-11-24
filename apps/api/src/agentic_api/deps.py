"""Dependencies shared by every router: context, principal, tenant unit of work.

Routers never construct services by hand or touch a session. They declare what
they need and FastAPI wires it:

.. code-block:: python

    @router.get("/widgets", dependencies=[Depends(require_permission("widgets:read"))])
    async def list_widgets(uow: Uow, page: Page) -> ...
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import Depends, Header, Query, Request

from agentic_core.errors import AuthenticationError, PermissionDeniedError
from agentic_core.security import constant_time_equals
from agentic_db.uow import UnitOfWork
from agentic_schemas.common import PageParams
from agentic_schemas.enums import AuthMethod
from agentic_services.admin import AdminService
from agentic_services.auth.principal import Principal
from agentic_services.auth.service import AuthService, is_api_key
from agentic_services.context import AppContext
from agentic_services.documents import DocumentService
from agentic_services.ratelimit import RateLimiter
from agentic_services.runs.service import RunService

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-CSRF-Token"


def session_cookie_name(ctx: AppContext) -> str:
    # The __Host- prefix makes browsers refuse the cookie unless it is Secure,
    # has Path=/ and no Domain, which blocks subdomain cookie injection.
    return "__Host-session" if ctx.settings.cookies_secure else "session"


def get_ctx(request: Request) -> AppContext:
    ctx: AppContext = request.app.state.ctx
    return ctx


Ctx = Annotated[AppContext, Depends(get_ctx)]


async def _authenticate(request: Request, ctx: AppContext) -> Principal:
    auth = AuthService(ctx)
    authorization = request.headers.get("authorization", "")
    scheme, _, credential = authorization.partition(" ")
    if scheme.lower() == "bearer" and credential.strip():
        token = credential.strip()
        return await (auth.from_api_key(token) if is_api_key(token) else auth.from_bearer(token))
    api_key = request.headers.get("x-api-key")
    if api_key:
        return await auth.from_api_key(api_key)
    session_id = request.cookies.get(session_cookie_name(ctx))
    if session_id:
        principal = await auth.from_session(session_id)
        if principal is not None:
            return principal
    raise AuthenticationError("sign in or provide an API key")


async def get_principal(request: Request, ctx: Ctx) -> Principal:
    """Authenticate the request, enforce CSRF for cookie sessions and rate limits."""
    cached: Principal | None = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal = await _authenticate(request, ctx)

    if principal.auth_method == AuthMethod.SESSION and request.method not in SAFE_METHODS:
        # Cookies are sent automatically by browsers, so state changing requests
        # must also prove they come from our own frontend.
        supplied = request.headers.get(CSRF_HEADER, "")
        if not principal.csrf_token or not constant_time_equals(supplied, principal.csrf_token):
            raise PermissionDeniedError("missing or invalid CSRF token")

    settings = ctx.settings
    limiter = RateLimiter(ctx.kv, enabled=settings.rate_limit_enabled)
    await limiter.check(
        "user", principal.rate_limit_identity, limit=settings.rate_limit_user_per_minute
    )
    await limiter.check(
        "tenant", str(principal.tenant_id), limit=settings.rate_limit_tenant_per_minute
    )

    structlog.contextvars.bind_contextvars(
        tenant_id=str(principal.tenant_id),
        user_id=str(principal.user_id) if principal.user_id else None,
    )
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_permission(permission: str) -> Callable[[Principal], Awaitable[Principal]]:
    """Dependency factory: 403 unless the caller holds ``permission``."""

    async def checker(principal: CurrentPrincipal) -> Principal:
        if not principal.has(permission):
            raise PermissionDeniedError(f"this action requires the '{permission}' permission")
        return principal

    return checker


async def get_uow(principal: CurrentPrincipal, ctx: Ctx) -> AsyncIterator[UnitOfWork]:
    """One transaction per request, scoped to the caller's tenant.

    Commits when the handler returns, rolls back if it raises, then runs
    ``uow.on_commit`` callbacks (job dispatch, events).
    """
    async with ctx.database.unit_of_work(principal.tenant_id) as uow:
        yield uow


# scope="function": the transaction is committed after the handler returns and
# *before* the response is sent, so a client never sees a 2xx for data that
# then failed to commit, and its next request always sees its own write.
Uow = Annotated[UnitOfWork, Depends(get_uow, scope="function")]


def get_page(
    cursor: Annotated[
        str | None, Query(max_length=512, description="Opaque cursor from a previous page")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    order: Annotated[str, Query(pattern="^(asc|desc)$", description="Creation order")] = "desc",
) -> PageParams:
    return PageParams.model_validate({"cursor": cursor, "limit": limit, "order": order})


Page = Annotated[PageParams, Depends(get_page)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=255,
        description="Makes the request safe to retry: the same key returns the same run.",
    ),
]


def get_run_service(ctx: Ctx, uow: Uow, principal: CurrentPrincipal) -> RunService:
    return RunService(ctx, uow, principal)


def get_document_service(ctx: Ctx, uow: Uow, principal: CurrentPrincipal) -> DocumentService:
    return DocumentService(ctx, uow, principal)


def get_admin_service(ctx: Ctx, uow: Uow, principal: CurrentPrincipal) -> AdminService:
    return AdminService(uow, principal, secret=ctx.settings.secret_key.get_secret_value())


Runs = Annotated[RunService, Depends(get_run_service)]
Documents = Annotated[DocumentService, Depends(get_document_service)]
Admin = Annotated[AdminService, Depends(get_admin_service)]
