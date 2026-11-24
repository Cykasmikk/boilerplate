"""Background worker (arq on Redis).

Jobs:

* ``execute_run``      run or resume an agent run (queued mode, approvals);
* ``ingest_document``  parse, chunk and embed an uploaded document;
* ``reap_stale_runs``  every 20 seconds, re enqueue runs whose executor died.

Start with ``python -m agentic_worker``; ``--check`` is the container health
probe. Scale by adding replicas: jobs carry only identifiers and all state is
in Postgres, so any worker can pick up any job.
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, ClassVar, cast
from uuid import UUID

from arq import cron, func
from arq.typing import WorkerCoroutine
from arq.worker import check_health, run_worker

from agentic_core.clock import utcnow
from agentic_core.logging import configure_logging, get_logger
from agentic_core.settings import Settings, get_settings
from agentic_core.telemetry import setup_telemetry, shutdown_telemetry
from agentic_jobs.queue import EXECUTE_RUN, INGEST_DOCUMENT, redis_settings
from agentic_services.context import AppContext, create_context
from agentic_services.documents import run_ingestion
from agentic_services.runs.executor import RunExecutor

log = get_logger(__name__)

RUN_JOB_TIMEOUT_SECONDS = 3600
INGEST_JOB_TIMEOUT_SECONDS = 900


def _app(job_ctx: dict[Any, Any]) -> AppContext:
    app: AppContext = job_ctx["app"]
    return app


async def execute_run(job_ctx: dict[Any, Any], payload: dict[str, str]) -> None:
    await RunExecutor(_app(job_ctx)).execute(UUID(payload["tenant_id"]), UUID(payload["run_id"]))


async def ingest_document(job_ctx: dict[Any, Any], payload: dict[str, str]) -> None:
    await run_ingestion(_app(job_ctx), UUID(payload["tenant_id"]), UUID(payload["document_id"]))


async def reap_stale_runs(job_ctx: dict[Any, Any]) -> int:
    """Find runs that lost their executor and put them back on the queue.

    Duplicates are harmless: the per run lock lets only one executor proceed,
    and a resumed run continues from its last committed step.
    """
    app = _app(job_ctx)
    threshold = utcnow() - timedelta(seconds=app.settings.run_stale_after_seconds)
    async with app.database.system() as system:
        stale = [(run.tenant_id, run.id) for run in await system.stale_runs(threshold)]
    for tenant_id, run_id in stale:
        log.warning("requeueing_stale_run", run_id=str(run_id), tenant_id=str(tenant_id))
        await app.jobs.enqueue(EXECUTE_RUN, {"tenant_id": str(tenant_id), "run_id": str(run_id)})
    return len(stale)


def _job(function: Callable[..., Awaitable[Any]]) -> WorkerCoroutine:
    """arq types jobs as ``(ctx, *args, **kwargs)``; ours declare their payload explicitly."""
    return cast(WorkerCoroutine, function)


async def startup(job_ctx: dict[Any, Any]) -> None:
    settings = get_settings()
    setup_telemetry(settings, service="worker")
    job_ctx["app"] = await create_context(settings)
    log.info("worker_started", environment=settings.environment)


async def shutdown(job_ctx: dict[Any, Any]) -> None:
    app = job_ctx.get("app")
    if isinstance(app, AppContext):
        await app.aclose()
    shutdown_telemetry()
    log.info("worker_stopped")


def worker_settings(settings: Settings) -> type:
    """Build the arq settings class from application settings."""

    class WorkerSettings:
        functions: ClassVar[list[Any]] = [
            # Safe to retry: execution is guarded by a lock and resumes from
            # persisted state. arq retries when a worker is stopped mid job.
            func(_job(execute_run), name=EXECUTE_RUN, timeout=RUN_JOB_TIMEOUT_SECONDS, max_tries=5),
            func(
                _job(ingest_document),
                name=INGEST_DOCUMENT,
                timeout=INGEST_JOB_TIMEOUT_SECONDS,
                max_tries=3,
            ),
        ]
        cron_jobs: ClassVar[list[Any]] = [
            cron(_job(reap_stale_runs), second={0, 20, 40}, run_at_startup=True),
        ]
        on_startup = startup
        on_shutdown = shutdown
        redis_settings = redis_settings(settings.redis_url)
        max_jobs = 10
        keep_result = 0
        health_check_interval = 15

    return WorkerSettings


def main() -> None:
    settings = get_settings()
    configure_logging(settings, service="worker")
    settings_cls = worker_settings(settings)
    if "--check" in sys.argv:
        sys.exit(check_health(settings_cls))
    run_worker(settings_cls)


if __name__ == "__main__":
    main()
