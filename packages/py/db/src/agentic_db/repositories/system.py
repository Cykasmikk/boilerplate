"""Cross tenant lookups for trusted code paths only.

Used before a tenant is known (authentication) and by platform jobs (release
tasks, the stale run reaper). Request handlers never receive this class; they
get a tenant scoped :class:`agentic_db.uow.UnitOfWork`.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentic_db.models import ApiKey, Permission, Run, Tenant
from agentic_schemas.enums import RunStatus


class SystemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def tenant_by_slug(self, slug: str) -> Tenant | None:
        stmt = select(Tenant).where(Tenant.slug == slug, Tenant.deleted_at.is_(None))
        return (await self.session.scalars(stmt)).one_or_none()

    async def tenant(self, tenant_id: UUID) -> Tenant | None:
        tenant = await self.session.get(Tenant, tenant_id)
        return tenant if tenant is not None and tenant.deleted_at is None else None

    async def tenants(self) -> list[Tenant]:
        stmt = select(Tenant).where(Tenant.deleted_at.is_(None)).order_by(Tenant.slug)
        return list(await self.session.scalars(stmt))

    async def add_tenant(self, slug: str, name: str) -> Tenant:
        tenant = Tenant(slug=slug, name=name)
        self.session.add(tenant)
        await self.session.flush()
        return tenant

    async def api_key_by_prefix(self, prefix: str) -> ApiKey | None:
        stmt = select(ApiKey).where(ApiKey.prefix == prefix)
        return (await self.session.scalars(stmt)).one_or_none()

    async def permissions(self) -> list[Permission]:
        return list(await self.session.scalars(select(Permission).order_by(Permission.name)))

    async def sync_permissions(self, catalogue: dict[str, str]) -> None:
        """Insert or update the permission catalogue. Never deletes rows in use."""
        existing = {permission.name: permission for permission in await self.permissions()}
        for name, description in catalogue.items():
            if name in existing:
                existing[name].description = description
            else:
                self.session.add(Permission(name=name, description=description))
        await self.session.flush()

    async def stale_runs(self, before: datetime, limit: int = 100) -> list[Run]:
        """Runs whose executor disappeared.

        Either marked running with no recent heartbeat (the process died mid run)
        or still queued long after creation (it died before starting).
        """
        stmt = (
            select(Run)
            .where(
                or_(
                    and_(
                        Run.status == RunStatus.RUNNING,
                        or_(Run.heartbeat_at.is_(None), Run.heartbeat_at < before),
                    ),
                    and_(Run.status == RunStatus.QUEUED, Run.updated_at < before),
                )
            )
            .order_by(Run.id)
            .limit(limit)
        )
        return list(await self.session.scalars(stmt))
