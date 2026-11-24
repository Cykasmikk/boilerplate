"""Liveness and readiness probes (unauthenticated, unversioned)."""

from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import text

from agentic_api.deps import Ctx
from agentic_core.logging import get_logger
from agentic_db import migrate
from agentic_schemas.api import HealthStatus

log = get_logger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthStatus)
async def healthz() -> HealthStatus:
    """Liveness: the process is up. Deliberately checks nothing else, so a slow
    database never causes the orchestrator to restart healthy pods."""
    return HealthStatus(status="ok")


@router.get("/readyz", response_model=HealthStatus)
async def readyz(ctx: Ctx, response: Response) -> HealthStatus:
    """Readiness: database reachable, Redis reachable, migrations at head."""
    checks: dict[str, str] = {}

    async def check(name: str, probe: object) -> None:
        try:
            ok = await probe  # type: ignore[misc]
            checks[name] = "ok" if ok else "failed"
        except Exception as exc:
            log.warning("readiness_check_failed", check=name, error=type(exc).__name__)
            checks[name] = "failed"

    async def database() -> bool:
        async with ctx.engine.connect() as connection:
            await connection.execute(text("select 1"))
        return True

    await check("database", database())
    await check("redis", ctx.kv.ping())
    await check("migrations", migrate.is_at_head(ctx.engine))

    ready = all(value == "ok" for value in checks.values())
    if not ready:
        response.status_code = 503
    return HealthStatus(status="ok" if ready else "degraded", checks=checks)
