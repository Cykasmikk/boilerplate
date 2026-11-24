"""Executes runs. Used by the API (inline mode) and the worker (queued mode).

Exactly one executor works on a run at a time: a Redis lock with a TTL guards
it, and a heartbeat keeps both the lock and ``runs.heartbeat_at`` fresh. If the
process dies, the lock expires, the heartbeat goes stale, and the worker's
reaper re enqueues the run, which then resumes from its last committed step.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from uuid import UUID

from agentic_core.errors import ConflictError
from agentic_core.logging import bind_context, get_logger
from agentic_core.security import generate_token
from agentic_jobs.queue import EXECUTE_RUN
from agentic_rag.retrieval import Embedder, PgRetriever
from agentic_runtime.engines import AgentEngine, EngineContext
from agentic_runtime.loop import RunOutcome
from agentic_runtime.memory import MemoryStrategy, SummarizingMemory, WindowMemory
from agentic_runtime.tools.base import ToolContext
from agentic_schemas.enums import RunMode, RunStatus
from agentic_services.context import AppContext
from agentic_services.documents import KnowledgeBaseNotes
from agentic_services.runs.store import SqlRunStore

log = get_logger(__name__)


def lock_key(run_id: UUID) -> str:
    return f"run:{run_id}:lock"


class RunExecutor:
    def __init__(self, ctx: AppContext) -> None:
        self._ctx = ctx

    async def dispatch(self, tenant_id: UUID, run_id: UUID, mode: RunMode) -> None:
        """Start executing a run: in this process, or by handing it to the worker.

        Call only after the transaction that created or resumed the run has
        committed (``uow.on_commit``), so the executor can see it.
        """
        if mode == RunMode.INLINE:
            self._ctx.spawn(self.execute(tenant_id, run_id), name=f"run:{run_id}")
        else:
            await self._ctx.jobs.enqueue(
                EXECUTE_RUN, {"tenant_id": str(tenant_id), "run_id": str(run_id)}
            )

    async def execute(self, tenant_id: UUID, run_id: UUID) -> RunOutcome | None:
        """Run to completion, pause or failure. Returns None if nothing was done."""
        with bind_context(run_id=str(run_id), tenant_id=str(tenant_id)):
            settings = self._ctx.settings
            token = generate_token(16)
            lock_ttl = int(
                max(settings.run_stale_after_seconds, settings.run_heartbeat_seconds * 3)
            )
            if not await self._ctx.kv.set(lock_key(run_id), token, ttl=lock_ttl, nx=True):
                log.info("run_already_executing")
                return None
            store = SqlRunStore(self._ctx.database, tenant_id)
            heartbeat = asyncio.create_task(
                self._heartbeat(store, run_id, token, lock_ttl), name=f"heartbeat:{run_id}"
            )
            try:
                engine = await self._engine(store, tenant_id, run_id)
                if engine is None:
                    return None
                return await engine.run(run_id)
            except ConflictError as exc:
                log.info("run_not_executable", reason=exc.detail)
                return None
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
                await self._ctx.kv.release(lock_key(run_id), token)

    async def _heartbeat(self, store: SqlRunStore, run_id: UUID, token: str, lock_ttl: int) -> None:
        interval = self._ctx.settings.run_heartbeat_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                await store.heartbeat(run_id)
                await self._ctx.kv.set(lock_key(run_id), token, ttl=lock_ttl)
            except Exception:
                # A missed beat is harmless; the next one retries.
                log.warning("run_heartbeat_failed", exc_info=True)

    async def _engine(
        self, store: SqlRunStore, tenant_id: UUID, run_id: UUID
    ) -> AgentEngine | None:
        ctx = self._ctx
        async with ctx.database.unit_of_work(tenant_id) as uow:
            run = await uow.runs.get(run_id)
            if run is None:
                log.warning("run_missing")
                return None
            if run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                log.info("run_not_executable", status=run.status.value)
                return None
            agent_row = await uow.agents.require(run.agent_id)
            user_id, permissions = run.user_id, frozenset(run.permissions)

        agent = ctx.agents.require(agent_row.slug)
        embedder = Embedder(ctx.models.route("embedding"), ctx.settings.embedding_dimensions)
        services: Mapping[str, object] = {
            "retriever": PgRetriever(ctx.database, tenant_id, embedder),
            "notes": KnowledgeBaseNotes(ctx, tenant_id, user_id),
            "egress": ctx.egress,
            "http": ctx.http,
        }
        memory: MemoryStrategy = WindowMemory()
        if agent.memory == "summary":
            memory = SummarizingMemory(WindowMemory(), ctx.models.route("fast"))
        return ctx.engines.create(
            EngineContext(
                agent=agent,
                model=ctx.models.route(agent.model),
                tools=ctx.tools,
                store=store,
                events=ctx.events,
                limits=ctx.run_limits,
                tool_context=ToolContext(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    permissions=permissions,
                    services=services,
                ),
                guardrails=ctx.guardrails,
                memory=memory,
                tool_timeout=ctx.settings.tool_timeout_seconds,
                max_output_tokens=ctx.settings.llm_max_output_tokens,
            )
        )
