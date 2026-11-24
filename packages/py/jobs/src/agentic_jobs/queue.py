"""Background job queue behind an interface.

Application code depends on :class:`JobQueue` only. The default backend is
arq on Redis; to move to Celery, Temporal or a cloud queue implement the two
methods below and construct it in ``agentic_services.context`` (ADR 0005).

Jobs are identified by name and carry a small JSON payload of identifiers.
State lives in Postgres, so a job can always be retried or re enqueued.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

EXECUTE_RUN = "execute_run"
INGEST_DOCUMENT = "ingest_document"

JobHandler = Callable[[dict[str, Any]], Awaitable[None]]


class JobQueue(Protocol):
    async def enqueue(
        self, name: str, payload: Mapping[str, Any], *, delay_seconds: float = 0
    ) -> None: ...

    async def aclose(self) -> None: ...


def redis_settings(url: str) -> RedisSettings:
    return RedisSettings.from_dsn(url)


class ArqJobQueue:
    def __init__(self, pool: ArqRedis) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, redis_url: str) -> ArqJobQueue:
        return cls(await create_pool(redis_settings(redis_url)))

    async def enqueue(
        self, name: str, payload: Mapping[str, Any], *, delay_seconds: float = 0
    ) -> None:
        await self._pool.enqueue_job(
            name, dict(payload), _defer_by=delay_seconds if delay_seconds > 0 else None
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


class InMemoryJobQueue:
    """Records jobs; ``drain`` runs them with registered handlers (tests, evals)."""

    def __init__(self, handlers: Mapping[str, JobHandler] | None = None) -> None:
        self.handlers: dict[str, JobHandler] = dict(handlers or {})
        self.jobs: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(
        self, name: str, payload: Mapping[str, Any], *, delay_seconds: float = 0
    ) -> None:
        self.jobs.append((name, dict(payload)))

    async def drain(self) -> int:
        """Run queued jobs (including ones enqueued while draining). Returns the count."""
        executed = 0
        while self.jobs:
            name, payload = self.jobs.pop(0)
            await self.handlers[name](payload)
            executed += 1
        return executed

    async def aclose(self) -> None:
        return None
