"""Sign in, sign out and "who am I"."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from fastapi.responses import RedirectResponse

from agentic_api.deps import Ctx, CurrentPrincipal, session_cookie_name
from agentic_api.errors import PROBLEM_RESPONSES
from agentic_core.errors import NotFoundError
from agentic_schemas.api import AuthConfig, LoginRequest, Me, TenantOut, TokenResponse
from agentic_schemas.enums import AuthMethod
from agentic_services.auth.principal import Principal
from agentic_services.auth.service import AuthService
from agentic_services.context import AppContext

router = APIRouter(prefix="/auth", tags=["auth"])

_DEV_TOKEN_TTL_SECONDS = 3600


def _me(principal: Principal) -> Me:
    return Me(
        user_id=principal.user_id,
        email=principal.email,
        display_name=principal.display_name,
        tenant=TenantOut(
            id=principal.tenant_id, slug=principal.tenant_slug, name=principal.tenant_name
        ),
        roles=list(principal.roles),
        permissions=sorted(principal.permissions),
        auth_method=principal.auth_method,
        csrf_token=principal.csrf_token,
    )


def _set_session_cookie(response: Response, ctx: AppContext, session_id: str) -> None:
    response.set_cookie(
        session_cookie_name(ctx),
        session_id,
        max_age=ctx.settings.session_absolute_ttl_seconds,
        path="/",
        httponly=True,  # never readable by JavaScript
        secure=ctx.settings.cookies_secure,
        samesite="lax",
    )


@router.get("/config", response_model=AuthConfig)
async def get_auth_config(ctx: Ctx) -> AuthConfig:
    """Which sign in methods this deployment offers (public)."""
    if ctx.oidc is not None:
        return AuthConfig(
            mode="oidc", oidc_login_url="/api/v1/auth/oidc/login", provider_name="Single sign on"
        )
    return AuthConfig(mode="dev")


@router.post("/login", response_model=Me, responses=PROBLEM_RESPONSES)
async def login(body: LoginRequest, response: Response, ctx: Ctx) -> Me:
    """Password sign in against the built in dev issuer. Disabled with OIDC."""
    auth = AuthService(ctx)
    principal = await auth.start_session(await auth.login_password(body.email, body.password))
    assert principal.session_id is not None
    _set_session_cookie(response, ctx, principal.session_id)
    return _me(principal)


@router.post("/token", response_model=TokenResponse, responses=PROBLEM_RESPONSES)
async def issue_dev_token(body: LoginRequest, ctx: Ctx) -> TokenResponse:
    """Exchange dev credentials for a bearer token (scripts, API clients). Dev issuer only."""
    principal = await AuthService(ctx).login_password(body.email, body.password)
    assert ctx.dev_issuer is not None
    assert principal.email is not None
    token = ctx.dev_issuer.issue(
        subject=f"dev|{principal.user_id}",
        email=principal.email,
        name=principal.display_name,
        tenant=principal.tenant_slug,
        ttl_seconds=_DEV_TOKEN_TTL_SECONDS,
    )
    return TokenResponse(access_token=token, expires_in=_DEV_TOKEN_TTL_SECONDS)


@router.get("/.well-known/jwks.json", include_in_schema=False)
async def dev_jwks(ctx: Ctx) -> dict[str, Any]:
    if ctx.dev_issuer is None:
        raise NotFoundError()
    return ctx.dev_issuer.jwks()


@router.get("/oidc/login", include_in_schema=False)
async def oidc_login(
    ctx: Ctx, return_to: Annotated[str | None, Query(max_length=512)] = None
) -> RedirectResponse:
    if ctx.oidc is None:
        raise NotFoundError()
    return RedirectResponse(await ctx.oidc.authorization_url(return_to), status_code=302)


@router.get("/oidc/callback", include_in_schema=False)
async def oidc_callback(
    ctx: Ctx,
    code: Annotated[str, Query(max_length=4096)],
    state: Annotated[str, Query(max_length=512)],
) -> RedirectResponse:
    if ctx.oidc is None:
        raise NotFoundError()
    claims, return_to = await ctx.oidc.complete(code=code, state=state)
    auth = AuthService(ctx)
    principal = await auth.start_session(await auth.from_claims(claims, AuthMethod.SESSION))
    assert principal.session_id is not None
    response = RedirectResponse(return_to, status_code=303)
    _set_session_cookie(response, ctx, principal.session_id)
    return response


@router.get("/me", response_model=Me, responses=PROBLEM_RESPONSES)
async def get_me(principal: CurrentPrincipal) -> Me:
    """The signed in principal, its permissions and the CSRF token for this session."""
    return _me(principal)


@router.post("/logout", status_code=204, responses=PROBLEM_RESPONSES)
async def logout(principal: CurrentPrincipal, ctx: Ctx, response: Response) -> None:
    if principal.session_id:
        await AuthService(ctx).end_session(principal.session_id)
    response.delete_cookie(session_cookie_name(ctx), path="/")
