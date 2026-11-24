"""Unit of work: one transaction, one tenant, all repositories."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentic_db.repositories.system import SystemRepository
from agentic_db.repositories.tenant import (
    AgentRepository,
    ApiKeyRepository,
    ApprovalRepository,
    AuditLogRepository,
    ChunkRepository,
    DocumentRepository,
    EmbeddingRepository,
    MessageRepository,
    PromptVersionRepository,
    RoleRepository,
    RunRepository,
    RunStepRepository,
    ThreadRepository,
    ToolCallRepository,
    UsageEventRepository,
    UserRepository,
)
from agentic_db.session import SYSTEM_SCOPE, bind_tenant_scope


class UnitOfWork:
    """Tenant scoped gateway to the database for one unit of work."""

    def __init__(self, session: AsyncSession, tenant_id: UUID) -> None:
        self.session = session
        self.tenant_id = tenant_id
        self.users = UserRepository(session, tenant_id)
        self.roles = RoleRepository(session, tenant_id)
        self.api_keys = ApiKeyRepository(session, tenant_id)
        self.audit_logs = AuditLogRepository(session, tenant_id)
        self.agents = AgentRepository(session, tenant_id)
        self.prompt_versions = PromptVersionRepository(session, tenant_id)
        self.threads = ThreadRepository(session, tenant_id)
        self.messages = MessageRepository(session, tenant_id)
        self.runs = RunRepository(session, tenant_id)
        self.run_steps = RunStepRepository(session, tenant_id)
        self.tool_calls = ToolCallRepository(session, tenant_id)
        self.approvals = ApprovalRepository(session, tenant_id)
        self.usage_events = UsageEventRepository(session, tenant_id)
        self.documents = DocumentRepository(session, tenant_id)
        self.chunks = ChunkRepository(session, tenant_id)
        self.embeddings = EmbeddingRepository(session, tenant_id)
        self._after_commit: list[Callable[[], Awaitable[None]]] = []

    def on_commit(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run ``callback`` once this unit of work has committed successfully.

        Use it for side effects that must only happen when the data is durable
        and visible to other processes: enqueueing jobs, publishing events.
        """
        self._after_commit.append(callback)

    async def run_after_commit(self) -> None:
        callbacks, self._after_commit = self._after_commit, []
        for callback in callbacks:
            await callback()

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class Database:
    """Factory for sessions and units of work. One instance per process."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, rls_enabled: bool = False
    ) -> None:
        self._session_factory = session_factory
        self._rls_enabled = rls_enabled

    def _scoped(self, scope: UUID | str) -> AsyncSession:
        session = self._session_factory()
        if self._rls_enabled:
            bind_tenant_scope(session, scope)
        return session

    @asynccontextmanager
    async def unit_of_work(self, tenant_id: UUID) -> AsyncIterator[UnitOfWork]:
        """Commit on success, roll back on any exception."""
        async with self._scoped(tenant_id) as session:
            uow = UnitOfWork(session, tenant_id)
            try:
                yield uow
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
            await uow.run_after_commit()

    @asynccontextmanager
    async def system(self) -> AsyncIterator[SystemRepository]:
        """Cross tenant session for trusted platform code. Commits on success."""
        async with self._scoped(SYSTEM_SCOPE) as session:
            try:
                yield SystemRepository(session)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
