"""Pytest fixtures for integration tests against real Postgres and Redis.

Enable them with ``pytest_plugins = ["agentic_testing.fixtures"]`` (the root
``conftest.py`` does). Containers are started once per test session with
testcontainers; set ``TEST_DATABASE_URL`` / ``TEST_REDIS_URL`` to use existing
services instead (CI service containers).

Isolation: every test runs inside one database transaction that is rolled
back at the end, so tests never see each other's data and need no cleanup.
Application code still calls ``commit()``; those become savepoint releases.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker

from agentic_core.kv import MemoryStore
from agentic_core.security import hash_password
from agentic_core.settings import Settings, get_settings
from agentic_db import migrate
from agentic_db.models import Tenant, User
from agentic_db.session import create_engine
from agentic_db.uow import Database
from agentic_jobs.queue import EXECUTE_RUN, INGEST_DOCUMENT, InMemoryJobQueue
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.registry import ModelRegistry
from agentic_schemas.enums import AuthMethod
from agentic_services.auth.principal import Principal
from agentic_services.bootstrap import bootstrap, ensure_tenant
from agentic_services.context import AppContext, create_context
from agentic_services.documents import run_ingestion
from agentic_services.runs.executor import RunExecutor

POSTGRES_IMAGE = "pgvector/pgvector:0.8.7-pg18"
REDIS_IMAGE = "redis:8.12-alpine"
TEST_SECRET = "test-secret-key-not-for-production-0123456789"  # noqa: S105
PASSWORD = "correct-horse-battery-staple"  # noqa: S105


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    existing = os.environ.get("TEST_DATABASE_URL")
    if existing:
        yield existing
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(POSTGRES_IMAGE, driver="asyncpg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    existing = os.environ.get("TEST_REDIS_URL")
    if existing:
        yield existing
        return
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.waiting_utils import wait_for_logs

    with DockerContainer(REDIS_IMAGE).with_exposed_ports(6379) as container:
        wait_for_logs(container, "Ready to accept connections", timeout=60)
        yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"


def make_settings(
    database_url: str, redis_url: str = "redis://unused:6379/0", **overrides: Any
) -> Settings:
    values: dict[str, Any] = {
        "environment": "test",
        "database_url": database_url,
        "redis_url": redis_url,
        "secret_key": TEST_SECRET,
        "public_base_url": "http://test",
        "run_default_mode": "queued",
        "rate_limit_user_per_minute": 10_000,
        "rate_limit_tenant_per_minute": 100_000,
        "rate_limit_runs_per_minute": 10_000,
        "http_tool_egress_allowlist": [],
    }
    return Settings(**(values | overrides), _env_file=None)


@pytest.fixture(scope="session")
def settings(postgres_url: str) -> Settings:
    return make_settings(postgres_url)


@pytest.fixture(scope="session")
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    # Alembic reads the URL from process settings, so point those at the test database.
    os.environ["DATABASE_URL"] = settings.database_url
    os.environ["REDIS_URL"] = settings.redis_url
    get_settings.cache_clear()
    await migrate.upgrade("head")
    engine = create_engine(settings)
    yield engine
    await engine.dispose()


@pytest.fixture
async def connection(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            yield conn
        finally:
            await transaction.rollback()


@pytest.fixture
def database(connection: AsyncConnection) -> Database:
    factory = async_sessionmaker(
        bind=connection,
        expire_on_commit=False,
        autoflush=False,
        join_transaction_mode="create_savepoint",
    )
    return Database(factory)


@pytest.fixture
def fake_provider() -> FakeProvider:
    """The model used by ``ctx``. Heuristic by default; ``enqueue`` to script it."""
    return FakeProvider()


@pytest.fixture
async def ctx(
    settings: Settings, engine: AsyncEngine, database: Database, fake_provider: FakeProvider
) -> AsyncIterator[AppContext]:
    jobs = InMemoryJobQueue()
    context = await create_context(
        settings,
        engine=engine,
        database=database,
        kv=MemoryStore(),
        jobs=jobs,
        models=ModelRegistry(settings, providers={"fake": fake_provider}),
        connect_mcp=False,
    )

    async def execute(payload: dict[str, Any]) -> None:
        await RunExecutor(context).execute(UUID(payload["tenant_id"]), UUID(payload["run_id"]))

    async def ingest(payload: dict[str, Any]) -> None:
        await run_ingestion(context, UUID(payload["tenant_id"]), UUID(payload["document_id"]))

    jobs.handlers.update({EXECUTE_RUN: execute, INGEST_DOCUMENT: ingest})
    yield context
    await context.aclose()


@pytest.fixture
def jobs(ctx: AppContext) -> InMemoryJobQueue:
    """The in memory queue. Call ``await jobs.drain()`` to run what was enqueued."""
    assert isinstance(ctx.jobs, InMemoryJobQueue)
    return ctx.jobs


@dataclass(frozen=True)
class TenantFixture:
    tenant: Tenant
    users: dict[str, User]

    @property
    def id(self) -> UUID:
        return self.tenant.id

    def principal(self, role: str = "admin") -> Principal:
        user = self.users[role]
        return Principal(
            tenant_id=self.tenant.id,
            tenant_slug=self.tenant.slug,
            tenant_name=self.tenant.name,
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            roles=tuple(user.roles),
            permissions=frozenset(user.permissions),
            auth_method=AuthMethod.BEARER,
        )


TenantFactory = Callable[[str], Awaitable[TenantFixture]]


@pytest.fixture
def make_tenant(ctx: AppContext) -> TenantFactory:
    """Create a tenant with one user per built in role: ``<role>@<slug>.example.com``."""

    async def factory(slug: str) -> TenantFixture:
        tenant = await ensure_tenant(ctx.database, slug, f"{slug.title()} Inc")
        await bootstrap(ctx.database, ctx.agents)
        users: dict[str, User] = {}
        async with ctx.database.unit_of_work(tenant.id) as uow:
            for role_name in ("admin", "member", "viewer"):
                role = await uow.roles.get_by_name(role_name)
                assert role is not None
                user = User(
                    email=f"{role_name}@{slug}.example.com",
                    display_name=f"{role_name.title()} of {slug}",
                    password_hash=_password_hash(),
                )
                user.role_rows = [role]
                users[role_name] = await uow.users.add(user)
        return TenantFixture(tenant=tenant, users=users)

    return factory


_HASH_CACHE: list[str] = []


def _password_hash() -> str:
    # Argon2 is deliberately slow; hash the shared test password once per session.
    if not _HASH_CACHE:
        _HASH_CACHE.append(hash_password(PASSWORD))
    return _HASH_CACHE[0]


@pytest.fixture
async def demo(make_tenant: TenantFactory, settings: Settings) -> TenantFixture:
    """The default tenant (``AUTH_DEFAULT_TENANT``), which dev logins sign in to."""
    return await make_tenant(settings.auth_default_tenant)


def bearer(ctx: AppContext, tenant: TenantFixture, role: str = "admin") -> dict[str, str]:
    """Authorization header with a dev issuer token for a user of any tenant."""
    assert ctx.dev_issuer is not None
    user = tenant.users[role]
    token = ctx.dev_issuer.issue(
        subject=f"test|{user.id}",
        email=user.email,
        name=user.display_name,
        tenant=tenant.tenant.slug,
    )
    return {"Authorization": f"Bearer {token}"}


def parse_sse(text: str) -> list[dict[str, Any]]:
    """Parse a Server Sent Events body into ``{"id", "event", "data"}`` dicts."""
    events: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        fields: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith(":") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            fields[key] = value.lstrip(" ")
        if "data" in fields:
            fields["data"] = json.loads(fields["data"])
            events.append(fields)
    return events
