"""Authentication: turn a credential into a :class:`Principal`.

Three credential types are accepted, in this order of precedence:

1. ``Authorization: Bearer <jwt>`` from the OIDC provider (or the dev issuer);
2. an API key (``X-API-Key`` or ``Authorization: Bearer ak_...``), for service
   to service and programmatic access;
3. the browser session cookie.

Users are provisioned just in time from token claims, so there is no separate
user import step when connecting an identity provider.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agentic_core.clock import utcnow
from agentic_core.errors import AuthenticationError, PermissionDeniedError
from agentic_core.logging import get_logger
from agentic_core.security import (
    API_KEY_PREFIX,
    constant_time_equals,
    keyed_hash,
    verify_password,
)
from agentic_db.models import Tenant, User
from agentic_db.uow import UnitOfWork
from agentic_schemas.enums import AuthMethod
from agentic_services.auth.principal import Principal
from agentic_services.context import AppContext
from agentic_services.ratelimit import RateLimiter

log = get_logger(__name__)

_LOGIN_ATTEMPTS = 10
_LOGIN_WINDOW_SECONDS = 900
_LAST_USED_GRANULARITY = timedelta(minutes=1)
_GENERIC_LOGIN_ERROR = "invalid email or password"


def is_api_key(credential: str) -> bool:
    return credential.startswith(f"{API_KEY_PREFIX}_")


def _email_verified(claims: dict[str, Any]) -> bool:
    """True only when the provider explicitly says the email is verified.

    A missing claim means *not* verified: several providers (Entra ID among
    them) omit it while letting users or tenant admins set ``email`` freely.
    Some providers send the value as the string ``"true"``.
    """
    value = claims.get("email_verified")
    return value is True or (isinstance(value, str) and value.lower() == "true")


class AuthService:
    def __init__(self, ctx: AppContext) -> None:
        self._ctx = ctx
        self._settings = ctx.settings
        self._limiter = RateLimiter(ctx.kv)

    # ------------------------------------------------------------ principals
    def _principal(
        self,
        tenant: Tenant,
        user: User,
        method: AuthMethod,
        *,
        session_id: str | None = None,
        csrf_token: str | None = None,
    ) -> Principal:
        if not user.is_active:
            raise PermissionDeniedError("this account has been deactivated")
        return Principal(
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            user_id=user.id,
            email=user.email,
            display_name=user.display_name or user.email,
            roles=tuple(user.roles),
            permissions=frozenset(user.permissions),
            auth_method=method,
            session_id=session_id,
            csrf_token=csrf_token,
        )

    async def _tenant(self, slug: str) -> Tenant:
        async with self._ctx.database.system() as system:
            tenant = await system.tenant_by_slug(slug)
        if tenant is None:
            # Tenants are created deliberately (release job or admin), never as a
            # side effect of a token that names an unknown tenant.
            raise PermissionDeniedError("your organisation is not set up on this platform")
        return tenant

    # --------------------------------------------------------------- session
    async def from_session(self, session_id: str) -> Principal | None:
        data = await self._ctx.sessions.get(session_id)
        if data is None:
            return None
        async with self._ctx.database.system() as system:
            tenant = await system.tenant(data.tenant_id)
        if tenant is None:
            return None
        async with self._ctx.database.unit_of_work(tenant.id) as uow:
            user = await uow.users.get(data.user_id)
            if user is None or not user.is_active:
                await self._ctx.sessions.delete(session_id)
                return None
            return self._principal(
                tenant, user, AuthMethod.SESSION, session_id=session_id, csrf_token=data.csrf_token
            )

    async def start_session(self, principal: Principal) -> Principal:
        """Create a browser session for an authenticated user."""
        assert principal.user_id is not None
        session_id, data = await self._ctx.sessions.create(principal.user_id, principal.tenant_id)
        return Principal(
            tenant_id=principal.tenant_id,
            tenant_slug=principal.tenant_slug,
            tenant_name=principal.tenant_name,
            user_id=principal.user_id,
            email=principal.email,
            display_name=principal.display_name,
            roles=principal.roles,
            permissions=principal.permissions,
            auth_method=AuthMethod.SESSION,
            session_id=session_id,
            csrf_token=data.csrf_token,
        )

    async def end_session(self, session_id: str) -> None:
        await self._ctx.sessions.delete(session_id)

    # -------------------------------------------------------- dev password
    async def login_password(self, email: str, password: str) -> Principal:
        """Dev issuer login. Disabled when ``AUTH_MODE=oidc``."""
        if self._ctx.dev_issuer is None:
            raise PermissionDeniedError("password sign in is disabled; use single sign on")
        await self._limiter.check(
            "login", email.lower(), limit=_LOGIN_ATTEMPTS, window=_LOGIN_WINDOW_SECONDS
        )
        tenant = await self._tenant(self._settings.auth_default_tenant)
        async with self._ctx.database.unit_of_work(tenant.id) as uow:
            user = await uow.users.get_by_email(email)
            # Always run the hash comparison so timing does not reveal which emails exist.
            valid = verify_password(password, user.password_hash if user else None)
            if user is None or not valid or not user.is_active:
                log.warning("login_failed", email=email.lower())
                raise AuthenticationError(_GENERIC_LOGIN_ERROR)
            user.last_login_at = utcnow()
            return self._principal(tenant, user, AuthMethod.SESSION)

    # ----------------------------------------------------------- bearer JWT
    async def from_bearer(self, token: str) -> Principal:
        claims = await self._ctx.verifier.verify(token)
        return await self.from_claims(claims, AuthMethod.BEARER)

    async def from_claims(self, claims: dict[str, Any], method: AuthMethod) -> Principal:
        """Find or provision the user described by validated token claims."""
        subject = str(claims["sub"])
        tenant_claim = self._settings.oidc_tenant_claim or "tenant"
        slug = str(claims.get(tenant_claim) or self._settings.auth_default_tenant)
        tenant = await self._tenant(slug)
        # Only the ``email`` claim identifies a mailbox. ``preferred_username`` and
        # friends are often user editable at the provider and are never trusted.
        email = str(claims.get("email") or "").lower()
        email_verified = _email_verified(claims)
        async with self._ctx.database.unit_of_work(tenant.id) as uow:
            user = await uow.users.get_by_subject(subject)
            if user is None and email:
                existing = await uow.users.get_by_email(email)
                if existing is not None:
                    # Link a pre created or dev seeded account only when the provider
                    # explicitly vouches for the address and no other identity has
                    # claimed the account yet. Anything else would let whoever controls
                    # an unverified email claim take over that account.
                    if not email_verified or existing.subject is not None:
                        log.warning(
                            "account_link_refused",
                            email=email,
                            email_verified=email_verified,
                            already_linked=existing.subject is not None,
                        )
                        raise PermissionDeniedError(
                            "this email address belongs to another account; "
                            "ask an administrator for access"
                        )
                    existing.subject = subject
                    user = existing
            if user is None:
                user = await self._provision(
                    uow, subject=subject, email=email, email_verified=email_verified, claims=claims
                )
            await self._sync_roles(uow, user, claims)
            user.last_login_at = utcnow()
            return self._principal(tenant, user, method)

    async def _provision(
        self,
        uow: UnitOfWork,
        *,
        subject: str,
        email: str,
        email_verified: bool,
        claims: dict[str, Any],
    ) -> User:
        if not email:
            raise AuthenticationError("the access token has no email claim")
        admins = {address.lower() for address in self._settings.auth_admin_emails}
        # AUTH_ADMIN_EMAILS grants admin only to a provider verified address.
        is_admin = email_verified and email in admins
        role_name = "admin" if is_admin else self._settings.auth_default_role
        role = await uow.roles.get_by_name(role_name)
        user = User(
            email=email,
            display_name=str(claims.get("name") or email.split("@")[0]),
            subject=subject,
        )
        user.role_rows = [role] if role is not None else []
        await uow.users.add(user)
        log.info("user_provisioned", email=email, role=role_name)
        return user

    async def _sync_roles(self, uow: UnitOfWork, user: User, claims: dict[str, Any]) -> None:
        """Mirror roles from the identity provider when a roles claim is configured."""
        claim = self._settings.oidc_roles_claim
        if not claim or claim not in claims:
            return
        raw = claims[claim]
        wanted = [str(item) for item in (raw if isinstance(raw, list) else [raw])]
        roles = await uow.roles.get_many(wanted)
        if roles and {role.name for role in roles} != set(user.roles):
            user.role_rows = roles
            log.info("user_roles_synced", email=user.email, roles=sorted(r.name for r in roles))

    # -------------------------------------------------------------- API keys
    async def from_api_key(self, key: str) -> Principal:
        parts = key.split("_", 2)
        if len(parts) != 3 or parts[0] != API_KEY_PREFIX:
            raise AuthenticationError("the API key is not valid")
        async with self._ctx.database.system() as system:
            row = await system.api_key_by_prefix(parts[1])
            expected = keyed_hash(key, self._settings.secret_key.get_secret_value())
            # Compare even when the prefix is unknown, to keep timing uniform.
            matches = constant_time_equals(row.key_hash if row else "0" * 64, expected)
            now = utcnow()
            if (
                row is None
                or not matches
                or row.revoked_at is not None
                or (row.expires_at is not None and row.expires_at <= now)
            ):
                raise AuthenticationError("the API key is not valid")
            tenant = await system.tenant(row.tenant_id)
            if tenant is None:
                raise AuthenticationError("the API key is not valid")
            if row.last_used_at is None or now - row.last_used_at > _LAST_USED_GRANULARITY:
                row.last_used_at = now
            return Principal(
                tenant_id=tenant.id,
                tenant_slug=tenant.slug,
                tenant_name=tenant.name,
                user_id=None,
                email=None,
                display_name=f"API key {row.name}",
                roles=(row.role,),
                permissions=frozenset(row.role_row.permissions),
                auth_method=AuthMethod.API_KEY,
                api_key_id=row.id,
            )
