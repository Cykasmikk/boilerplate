"""The authenticated caller."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from agentic_schemas.enums import AuthMethod


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is calling, for which tenant, with which permissions.

    Built once per request by ``AuthService`` and passed to services. A
    principal is either a user (session cookie or bearer token) or an API key.
    """

    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    user_id: UUID | None
    email: str | None
    display_name: str
    roles: tuple[str, ...]
    permissions: frozenset[str]
    auth_method: AuthMethod
    api_key_id: UUID | None = None
    session_id: str | None = None
    csrf_token: str | None = None

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def label(self) -> str:
        """Human readable identity for audit records."""
        return self.email or self.display_name

    @property
    def rate_limit_identity(self) -> str:
        return str(self.user_id or self.api_key_id)
