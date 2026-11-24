"""Tenant administration: users, roles, API keys and the audit log.

Every mutation is audited and guarded against privilege escalation: nobody can
grant a permission they do not hold themselves, whether through a role
assignment, a role edit or an API key.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from agentic_core.clock import utcnow
from agentic_core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from agentic_core.security import generate_api_key, keyed_hash
from agentic_db.models import ApiKey, AuditLog, Permission, Role, User
from agentic_db.repositories.base import PageResult
from agentic_db.uow import UnitOfWork
from agentic_schemas.api import ApiKeyCreate, RoleCreate, RoleUpdate, UserUpdate
from agentic_schemas.common import PageParams
from agentic_services.audit import record_audit
from agentic_services.auth.principal import Principal


class AdminService:
    def __init__(self, uow: UnitOfWork, principal: Principal, *, secret: str) -> None:
        self._uow = uow
        self._principal = principal
        self._secret = secret

    def _ensure_can_grant(self, permissions: Iterable[str]) -> None:
        missing = sorted(set(permissions) - self._principal.permissions)
        if missing:
            raise PermissionDeniedError(
                f"you cannot grant permissions you do not have: {', '.join(missing)}"
            )

    # ----------------------------------------------------------------- users
    async def list_users(self, params: PageParams) -> PageResult[User]:
        return await self._uow.users.paginate(params)

    async def update_user(self, user_id: UUID, body: UserUpdate) -> User:
        user = await self._uow.users.require(user_id)
        is_self = user.id == self._principal.user_id
        changes: dict[str, object] = {}
        if body.is_active is not None and body.is_active != user.is_active:
            if is_self:
                raise ConflictError("you cannot deactivate your own account")
            user.is_active = body.is_active
            changes["is_active"] = body.is_active
        if body.roles is not None and set(body.roles) != set(user.roles):
            roles = await self._uow.roles.get_many(body.roles)
            unknown = sorted(set(body.roles) - {role.name for role in roles})
            if unknown:
                raise UnprocessableError(f"unknown roles: {', '.join(unknown)}")
            self._ensure_can_grant(name for role in roles for name in role.permissions)
            if is_self and "admin:users" not in {p for r in roles for p in r.permissions}:
                raise ConflictError("you cannot remove your own user administration access")
            changes["roles"] = {"from": user.roles, "to": sorted(body.roles)}
            user.role_rows = roles
        if changes:
            await record_audit(
                self._uow,
                self._principal,
                "user.updated",
                target_type="user",
                target_id=str(user.id),
                detail={"email": user.email, **changes},
            )
            await self._uow.flush()
        return user

    # ----------------------------------------------------------------- roles
    async def permissions(self) -> list[Permission]:
        return list(await self._uow.session.scalars(select(Permission).order_by(Permission.name)))

    async def list_roles(self) -> list[Role]:
        return await self._uow.roles.list(order_by=[Role.name])

    async def _permission_rows(self, names: Iterable[str]) -> list[Permission]:
        wanted = set(names)
        rows = [row for row in await self.permissions() if row.name in wanted]
        unknown = sorted(wanted - {row.name for row in rows})
        if unknown:
            raise UnprocessableError(f"unknown permissions: {', '.join(unknown)}")
        return rows

    async def create_role(self, body: RoleCreate) -> Role:
        if await self._uow.roles.get_by_name(body.name) is not None:
            raise ConflictError(f"a role named {body.name!r} already exists")
        rows = await self._permission_rows(body.permissions)  # 422 for unknown names
        self._ensure_can_grant(body.permissions)
        role = Role(name=body.name, description=body.description)
        role.permission_rows = rows
        await self._uow.roles.add(role)
        await record_audit(
            self._uow,
            self._principal,
            "role.created",
            target_type="role",
            target_id=str(role.id),
            detail={"name": role.name, "permissions": role.permissions},
        )
        return role

    async def _editable_role(self, role_id: UUID) -> Role:
        role = await self._uow.roles.require(role_id)
        if role.is_system:
            raise ConflictError("built in roles cannot be changed; create a custom role instead")
        return role

    async def update_role(self, role_id: UUID, body: RoleUpdate) -> Role:
        role = await self._editable_role(role_id)
        before = role.permissions
        if body.description is not None:
            role.description = body.description
        if body.permissions is not None:
            rows = await self._permission_rows(body.permissions)
            self._ensure_can_grant(set(body.permissions) - set(before))
            role.permission_rows = rows
        await record_audit(
            self._uow,
            self._principal,
            "role.updated",
            target_type="role",
            target_id=str(role.id),
            detail={"name": role.name, "from": before, "to": role.permissions},
        )
        await self._uow.flush()
        return role

    async def delete_role(self, role_id: UUID) -> None:
        role = await self._editable_role(role_id)
        in_use = await self._uow.users.count(User.role_rows.any(Role.id == role.id))
        keys = await self._uow.api_keys.count(
            ApiKey.role_id == role.id, ApiKey.revoked_at.is_(None)
        )
        if in_use or keys:
            raise ConflictError("this role is still assigned to users or API keys")
        await record_audit(
            self._uow,
            self._principal,
            "role.deleted",
            target_type="role",
            target_id=str(role.id),
            detail={"name": role.name},
        )
        await self._uow.roles.delete(role)

    # -------------------------------------------------------------- API keys
    async def list_api_keys(self, params: PageParams) -> PageResult[ApiKey]:
        return await self._uow.api_keys.paginate(params)

    async def create_api_key(self, body: ApiKeyCreate) -> tuple[ApiKey, str]:
        """Create a key. The secret is returned once and only its hash is stored."""
        role = await self._uow.roles.get_by_name(body.role)
        if role is None:
            raise UnprocessableError(f"unknown role {body.role!r}")
        self._ensure_can_grant(role.permissions)
        secret, prefix = generate_api_key()
        key = ApiKey(
            name=body.name,
            prefix=prefix,
            key_hash=keyed_hash(secret, self._secret),
            role_id=role.id,
            created_by=self._principal.user_id,
            expires_at=(
                utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
            ),
        )
        await self._uow.api_keys.add(key)
        key.role_row = role
        await record_audit(
            self._uow,
            self._principal,
            "api_key.created",
            target_type="api_key",
            target_id=str(key.id),
            detail={"name": key.name, "prefix": prefix, "role": role.name},
        )
        return key, secret

    async def revoke_api_key(self, key_id: UUID) -> ApiKey:
        key = await self._uow.api_keys.get(key_id)
        if key is None:
            raise NotFoundError(f"API key {key_id} was not found")
        if key.revoked_at is None:
            key.revoked_at = utcnow()
            await record_audit(
                self._uow,
                self._principal,
                "api_key.revoked",
                target_type="api_key",
                target_id=str(key.id),
                detail={"name": key.name, "prefix": key.prefix},
            )
            await self._uow.flush()
        return key

    # ------------------------------------------------------------------ audit
    async def audit_log(self, params: PageParams, action: str | None) -> PageResult[AuditLog]:
        filters = [AuditLog.action == action] if action else []
        return await self._uow.audit_logs.paginate(params, *filters)
