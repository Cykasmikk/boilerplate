"""``just seed``: a demo tenant with users, roles and sample documents.

For local development and e2e tests only. It refuses to run in staging or
production, where users come from the identity provider.
"""

from __future__ import annotations

import asyncio
import sys

from agentic_agents.samples import SAMPLE_DOCUMENTS
from agentic_core.logging import configure_logging, get_logger
from agentic_core.security import hash_password, sha256_hex
from agentic_core.settings import get_settings
from agentic_db.models import Document, User
from agentic_jobs.queue import InMemoryJobQueue
from agentic_rag.parsing import CONTENT_TYPES
from agentic_schemas.enums import DocumentStatus
from agentic_services.bootstrap import bootstrap, ensure_tenant
from agentic_services.context import AppContext, create_context
from agentic_services.documents import run_ingestion

log = get_logger(__name__)

DEMO_TENANT = ("demo", "Demo Company")
#: (email, display name, role, password). Well known credentials: dev only.
DEMO_USERS = (
    ("admin@example.com", "Ada Admin", "admin", "demo-admin-password"),
    ("member@example.com", "Max Member", "member", "demo-member-password"),
    ("viewer@example.com", "Vera Viewer", "viewer", "demo-viewer-password"),
)


async def seed(ctx: AppContext) -> None:
    slug, name = DEMO_TENANT
    tenant = await ensure_tenant(ctx.database, slug, name)
    await bootstrap(ctx.database, ctx.agents)

    document_ids = []
    async with ctx.database.unit_of_work(tenant.id) as uow:
        for email, display_name, role_name, password in DEMO_USERS:
            if await uow.users.get_by_email(email) is not None:
                continue
            role = await uow.roles.get_by_name(role_name)
            user = User(
                email=email, display_name=display_name, password_hash=hash_password(password)
            )
            user.role_rows = [role] if role else []
            await uow.users.add(user)
        admin = await uow.users.get_by_email(DEMO_USERS[0][0])
        for filename, text in SAMPLE_DOCUMENTS:
            data = text.encode()
            digest = sha256_hex(data)
            existing = await uow.documents.get_by_sha256(digest)
            if existing is not None:
                if existing.status != DocumentStatus.READY:
                    document_ids.append(existing.id)
                continue
            document = await uow.documents.add(
                Document(
                    filename=filename,
                    title=filename,
                    content_type=CONTENT_TYPES["markdown"],
                    size_bytes=len(data),
                    sha256=digest,
                    uploaded_by=admin.id if admin else None,
                    content=data,
                )
            )
            document_ids.append(document.id)

    # Ingest here rather than through the worker so `just dev` starts with a
    # searchable knowledge base.
    for document_id in document_ids:
        await run_ingestion(ctx, tenant.id, document_id)
    log.info("seed_complete", tenant=slug, users=len(DEMO_USERS), ingested=len(document_ids))


async def _main() -> int:  # pragma: no cover - CLI entry point, run by `just` and compose
    settings = get_settings()
    configure_logging(settings, service="seed")
    if settings.is_production:
        log.error("seed_refused", reason="demo data must not be loaded outside dev and test")
        return 1
    ctx = await create_context(settings, jobs=InMemoryJobQueue(), connect_mcp=False)
    try:
        await seed(ctx)
    finally:
        await ctx.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
