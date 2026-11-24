"""The application context: every long lived dependency, built once per process.

The API and the worker both call :func:`create_context` at startup and
``aclose`` at shutdown. Services receive the context instead of reaching for
globals, which is also what makes them easy to test: tests build a context
with an in memory key value store, job queue and FakeProvider.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from agentic_agents.registry import build_agent_registry, build_tool_registry
from agentic_core.errors import ConfigurationError
from agentic_core.kv import KeyValueStore, RedisStore
from agentic_core.logging import get_logger
from agentic_core.net import EgressPolicy
from agentic_core.settings import Settings
from agentic_db.models import EMBEDDING_DIMENSIONS
from agentic_db.session import create_engine, create_session_factory
from agentic_db.uow import Database
from agentic_jobs.queue import ArqJobQueue, JobQueue
from agentic_runtime.agent import AgentRegistry, RunLimits
from agentic_runtime.engines import EngineRegistry
from agentic_runtime.guardrails import GuardrailPipeline, default_guardrails
from agentic_runtime.llm.registry import ModelRegistry
from agentic_runtime.mcp import McpToolLoader
from agentic_runtime.tools.base import ToolRegistry
from agentic_services.auth.oidc import OidcClient
from agentic_services.auth.sessions import SessionStore
from agentic_services.auth.tokens import DevIssuer, JwksVerifier, TokenVerifier
from agentic_services.runs.events import RunEventBus

log = get_logger(__name__)


@dataclass
class AppContext:
    settings: Settings
    engine: AsyncEngine
    database: Database
    kv: KeyValueStore
    jobs: JobQueue
    models: ModelRegistry
    tools: ToolRegistry
    agents: AgentRegistry
    engines: EngineRegistry
    guardrails: GuardrailPipeline
    egress: EgressPolicy
    http: httpx.AsyncClient
    events: RunEventBus
    sessions: SessionStore
    verifier: TokenVerifier
    dev_issuer: DevIssuer | None = None
    oidc: OidcClient | None = None
    mcp: McpToolLoader | None = None
    owns_engine: bool = True
    _background: set[asyncio.Task[Any]] = field(default_factory=set)

    @property
    def run_limits(self) -> RunLimits:
        return RunLimits(
            max_steps=self.settings.run_max_steps,
            max_tokens=self.settings.run_max_tokens,
            max_cost_usd=self.settings.run_max_cost_usd,
        )

    def spawn(self, coroutine: Coroutine[Any, Any, Any], *, name: str) -> asyncio.Task[Any]:
        """Run a coroutine in the background and keep a reference until it ends."""
        task = asyncio.create_task(coroutine, name=name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def drain(self, wait_seconds: float = 30.0) -> None:
        """Wait for background work to finish (tests, graceful shutdown)."""
        if self._background:
            await asyncio.wait(list(self._background), timeout=wait_seconds)

    async def aclose(self) -> None:
        # Inline runs that are still going are cancelled; they resume from their
        # last committed step when the reaper re enqueues them.
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
        if self.mcp is not None:
            await self.mcp.aclose()
        await self.models.aclose()
        await self.http.aclose()
        await self.jobs.aclose()
        await self.kv.aclose()
        if self.owns_engine:
            await self.engine.dispose()


async def create_context(
    settings: Settings,
    *,
    engine: AsyncEngine | None = None,
    database: Database | None = None,
    kv: KeyValueStore | None = None,
    jobs: JobQueue | None = None,
    models: ModelRegistry | None = None,
    connect_mcp: bool = True,
) -> AppContext:
    """Build the context. Keyword arguments replace real infrastructure in tests."""
    if settings.embedding_dimensions != EMBEDDING_DIMENSIONS:
        raise ConfigurationError(
            f"EMBEDDING_DIMENSIONS={settings.embedding_dimensions} does not match the database "
            f"vector column ({EMBEDDING_DIMENSIONS}); see docs/guides/extending.md"
        )
    owns_engine = engine is None
    engine = engine or create_engine(settings)
    database = database or Database(
        create_session_factory(engine), rls_enabled=settings.database_rls_enabled
    )
    kv = kv or RedisStore.from_url(settings.redis_url)
    jobs = jobs or await ArqJobQueue.connect(settings.redis_url)
    models = models or ModelRegistry(settings)
    resolved = models.validate()
    if models.uses_fake:
        log.warning("llm_using_fake_provider", hint="set LLM_MODEL_* to use a real model")
    log.info("llm_models_resolved", **resolved)

    http = httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=5.0),
        limits=httpx.Limits(max_connections=50),
        headers={"User-Agent": f"{settings.app_name}-agent/1.0"},
    )

    mcp: McpToolLoader | None = None
    mcp_tools = []
    if connect_mcp and settings.mcp_servers:
        mcp = McpToolLoader(settings.mcp_servers)
        mcp_tools = await mcp.start()

    secret = settings.secret_key.get_secret_value()
    dev_issuer: DevIssuer | None = None
    oidc: OidcClient | None = None
    verifier: TokenVerifier
    if settings.auth_mode == "oidc":
        jwks = JwksVerifier(
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience or settings.oidc_client_id,
            http=http,
        )
        verifier = jwks
        oidc = OidcClient(settings, http, kv, jwks)
    else:
        dev_issuer = DevIssuer(
            issuer=settings.public_base_url,
            private_key_pem=settings.auth_dev_private_key.get_secret_value(),
            audience=settings.app_name,
        )
        verifier = dev_issuer

    return AppContext(
        settings=settings,
        engine=engine,
        database=database,
        kv=kv,
        jobs=jobs,
        models=models,
        tools=build_tool_registry(mcp_tools),
        agents=build_agent_registry(),
        engines=EngineRegistry(),
        guardrails=default_guardrails(
            pii_redaction=settings.guardrail_pii_redaction,
            injection_mode=settings.guardrail_injection_mode,
        ),
        egress=EgressPolicy(settings.http_tool_egress_allowlist),
        http=http,
        events=RunEventBus(kv, ttl=settings.run_event_ttl_seconds),
        sessions=SessionStore(
            kv,
            secret=secret,
            idle_ttl=settings.session_ttl_seconds,
            absolute_ttl=settings.session_absolute_ttl_seconds,
        ),
        verifier=verifier,
        dev_issuer=dev_issuer,
        oidc=oidc,
        mcp=mcp,
        owns_engine=owns_engine,
    )
