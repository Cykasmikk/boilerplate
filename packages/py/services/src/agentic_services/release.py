"""Release task: migrate the database, then bootstrap platform data.

Run once per deployment before new application pods start:

* docker compose: the ``migrate`` service;
* Helm: a pre install / pre upgrade hook Job;
* ECS and others: a one off task with the same image and command.

``python -m agentic_services.release``
"""

from __future__ import annotations

import asyncio
import sys

from agentic_core.logging import configure_logging, get_logger
from agentic_core.settings import get_settings
from agentic_db import migrate
from agentic_jobs.queue import InMemoryJobQueue
from agentic_services.bootstrap import bootstrap
from agentic_services.context import create_context
from agentic_services.seed import seed

log = get_logger(__name__)


async def _main() -> int:  # pragma: no cover - CLI entry point, run by `just` and compose
    settings = get_settings()
    configure_logging(settings, service="release")
    await migrate.upgrade("head")
    log.info("migrations_applied", revision=migrate.head_revision())

    ctx = await create_context(settings, jobs=InMemoryJobQueue(), connect_mcp=False)
    try:
        await bootstrap(ctx.database, ctx.agents, default_tenant=settings.auth_default_tenant)
        if settings.environment == "dev" and settings.auth_mode == "dev":
            # Local and e2e stacks get the demo users so the first login works.
            await seed(ctx)
    finally:
        await ctx.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
