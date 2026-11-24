"""Tenants, users, RBAC, API keys and the admin audit log."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Column, ForeignKey, Index, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agentic_db.base import (
    Base,
    CreatedAtMixin,
    Entity,
    SoftDeleteMixin,
    TenantEntity,
    TimestampMixin,
)


class Tenant(TimestampMixin, SoftDeleteMixin, Entity):
    __tablename__ = "tenants"

    slug: Mapped[str] = mapped_column(String(63), unique=True)
    name: Mapped[str] = mapped_column(String(200))


role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column("permission_name", ForeignKey("permissions.name", ondelete="CASCADE"), primary_key=True),
)

user_roles = Table(
    "user_roles",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)


class Permission(Base):
    """Global catalogue of permissions. Rows are synced from code at release time."""

    __tablename__ = "permissions"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    description: Mapped[str] = mapped_column(String(500), default="")


class Role(TimestampMixin, TenantEntity):
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)

    name: Mapped[str] = mapped_column(String(63))
    description: Mapped[str] = mapped_column(String(500), default="")
    is_system: Mapped[bool] = mapped_column(default=False)

    permission_rows: Mapped[list[Permission]] = relationship(
        secondary=role_permissions, lazy="selectin"
    )

    @property
    def permissions(self) -> list[str]:
        return sorted(permission.name for permission in self.permission_rows)


class User(TimestampMixin, SoftDeleteMixin, TenantEntity):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        Index("ix_users_subject", "subject"),
    )

    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    #: ``sub`` claim of the identity provider; null for users created locally.
    subject: Mapped[str | None] = mapped_column(String(255), default=None)
    #: Argon2id hash. Only used by the dev issuer; null for OIDC users.
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    is_active: Mapped[bool] = mapped_column(default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(default=None)

    role_rows: Mapped[list[Role]] = relationship(secondary=user_roles, lazy="selectin")

    @property
    def roles(self) -> list[str]:
        return sorted(role.name for role in self.role_rows)

    @property
    def permissions(self) -> list[str]:
        return sorted({name for role in self.role_rows for name in role.permissions})


class ApiKey(TimestampMixin, TenantEntity):
    __tablename__ = "api_keys"

    name: Mapped[str] = mapped_column(String(100))
    #: Public, non secret part of the key used to find the row.
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    #: HMAC-SHA256 of the full key. The key itself is never stored.
    key_hash: Mapped[str] = mapped_column(String(64))
    role_id: Mapped[UUID] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"))
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)

    role_row: Mapped[Role] = relationship(lazy="joined", innerjoin=True)

    @property
    def role(self) -> str:
        return self.role_row.name


class AuditLog(CreatedAtMixin, TenantEntity):
    """Append only record of administrative and security relevant actions."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_tenant_created", "tenant_id", "created_at"),)

    actor_id: Mapped[UUID | None] = mapped_column(default=None)
    actor_label: Mapped[str] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(100))
    target_type: Mapped[str] = mapped_column(String(100))
    target_id: Mapped[str | None] = mapped_column(String(100), default=None)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    request_id: Mapped[str | None] = mapped_column(Text, default=None)
