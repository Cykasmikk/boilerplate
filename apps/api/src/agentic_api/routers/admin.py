"""Tenant administration: users, roles, API keys, audit log."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from agentic_api.deps import Admin, Page, require_permission
from agentic_api.errors import PROBLEM_RESPONSES
from agentic_api.routers.conversations import page_of
from agentic_schemas import api
from agentic_schemas.common import Page as PageOf

router = APIRouter(prefix="/admin", tags=["admin"], responses=PROBLEM_RESPONSES)


@router.get(
    "/users",
    response_model=PageOf[api.UserOut],
    dependencies=[Depends(require_permission("admin:users"))],
)
async def list_users(admin: Admin, page: Page) -> PageOf[api.UserOut]:
    return page_of(await admin.list_users(page), api.UserOut)


@router.patch(
    "/users/{user_id}",
    response_model=api.UserOut,
    dependencies=[Depends(require_permission("admin:users"))],
)
async def update_user(user_id: UUID, body: api.UserUpdate, admin: Admin) -> api.UserOut:
    """Activate or deactivate a user, or replace their roles."""
    return api.UserOut.model_validate(await admin.update_user(user_id, body))


@router.get(
    "/permissions",
    response_model=list[api.PermissionOut],
    dependencies=[Depends(require_permission("admin:roles"))],
)
async def list_permissions(admin: Admin) -> list[api.PermissionOut]:
    return [api.PermissionOut.model_validate(p) for p in await admin.permissions()]


@router.get(
    "/roles",
    response_model=list[api.RoleOut],
    dependencies=[Depends(require_permission("admin:roles"))],
)
async def list_roles(admin: Admin) -> list[api.RoleOut]:
    return [api.RoleOut.model_validate(role) for role in await admin.list_roles()]


@router.post(
    "/roles",
    response_model=api.RoleOut,
    status_code=201,
    dependencies=[Depends(require_permission("admin:roles"))],
)
async def create_role(body: api.RoleCreate, admin: Admin) -> api.RoleOut:
    return api.RoleOut.model_validate(await admin.create_role(body))


@router.patch(
    "/roles/{role_id}",
    response_model=api.RoleOut,
    dependencies=[Depends(require_permission("admin:roles"))],
)
async def update_role(role_id: UUID, body: api.RoleUpdate, admin: Admin) -> api.RoleOut:
    return api.RoleOut.model_validate(await admin.update_role(role_id, body))


@router.delete(
    "/roles/{role_id}",
    status_code=204,
    dependencies=[Depends(require_permission("admin:roles"))],
)
async def delete_role(role_id: UUID, admin: Admin) -> None:
    await admin.delete_role(role_id)


@router.get(
    "/api-keys",
    response_model=PageOf[api.ApiKeyOut],
    dependencies=[Depends(require_permission("admin:api_keys"))],
)
async def list_api_keys(admin: Admin, page: Page) -> PageOf[api.ApiKeyOut]:
    return page_of(await admin.list_api_keys(page), api.ApiKeyOut)


@router.post(
    "/api-keys",
    response_model=api.ApiKeyCreated,
    status_code=201,
    dependencies=[Depends(require_permission("admin:api_keys"))],
)
async def create_api_key(body: api.ApiKeyCreate, admin: Admin) -> api.ApiKeyCreated:
    """Create an API key. The secret is in this response only; it cannot be shown again."""
    key, secret = await admin.create_api_key(body)
    return api.ApiKeyCreated(**api.ApiKeyOut.model_validate(key).model_dump(), key=secret)


@router.delete(
    "/api-keys/{key_id}",
    response_model=api.ApiKeyOut,
    dependencies=[Depends(require_permission("admin:api_keys"))],
)
async def revoke_api_key(key_id: UUID, admin: Admin) -> api.ApiKeyOut:
    """Revoke a key. It stops working immediately and stays listed for audit."""
    return api.ApiKeyOut.model_validate(await admin.revoke_api_key(key_id))


@router.get(
    "/audit-log",
    response_model=PageOf[api.AuditLogOut],
    dependencies=[Depends(require_permission("admin:audit"))],
)
async def list_audit_log(
    admin: Admin,
    page: Page,
    action: Annotated[str | None, Query(max_length=100, description="Exact action name")] = None,
) -> PageOf[api.AuditLogOut]:
    return page_of(await admin.audit_log(page, action), api.AuditLogOut)
