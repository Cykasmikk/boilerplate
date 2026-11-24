"""Idempotent platform bootstrap, run on every release.

Brings the database in line with what the code declares: the permission
catalogue, each tenant's built in roles and its agents. Safe to run any number
of times and from several replicas.
"""

from __future__ import annotations

from uuid import UUID

from agentic_core.logging import get_logger
from agentic_db.models import Agent, Permission, Role, Tenant
from agentic_db.uow import Database, UnitOfWork
from agentic_runtime.agent import AgentRegistry
from agentic_services.auth.permissions import PERMISSIONS, SYSTEM_ROLES

log = get_logger(__name__)


async def ensure_tenant(database: Database, slug: str, name: str) -> Tenant:
    async with database.system() as system:
        tenant = await system.tenant_by_slug(slug)
        if tenant is None:
            tenant = await system.add_tenant(slug, name)
            log.info("tenant_created", slug=slug)
        return tenant


async def sync_tenant(uow: UnitOfWork, agents: AgentRegistry) -> None:
    """Built in roles and agents for one tenant."""
    for name, (description, permission_names) in SYSTEM_ROLES.items():
        role = await uow.roles.get_by_name(name)
        if role is None:
            role = Role(name=name, description=description, is_system=True)
            role.permission_rows = []
            await uow.roles.add(role)
        role.description = description
        role.is_system = True
        if set(role.permissions) != set(permission_names):
            role.permission_rows = [
                row
                for row in [await uow.session.get(Permission, n) for n in permission_names]
                if row is not None
            ]
    for definition in agents.all():
        agent = await uow.agents.get_by_slug(definition.slug)
        if agent is None:
            agent = Agent(slug=definition.slug, prompt_name=definition.prompt.name, name="")
            await uow.agents.add(agent)
        agent.name = definition.name
        agent.description = definition.description
        agent.model = definition.model
        agent.tools = list(definition.tools)
        agent.prompt_name = definition.prompt.name
    await uow.flush()


async def bootstrap(
    database: Database, agents: AgentRegistry, *, default_tenant: str | None = None
) -> list[UUID]:
    """Sync permissions, then roles and agents of every tenant. Returns tenant ids."""
    async with database.system() as system:
        await system.sync_permissions(PERMISSIONS)
    if default_tenant:
        await ensure_tenant(database, default_tenant, default_tenant.replace("-", " ").title())
    async with database.system() as system:
        tenant_ids = [tenant.id for tenant in await system.tenants()]
    for tenant_id in tenant_ids:
        async with database.unit_of_work(tenant_id) as uow:
            await sync_tenant(uow, agents)
    log.info("bootstrap_complete", tenants=len(tenant_ids), agents=len(agents.all()))
    return tenant_ids
