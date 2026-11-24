"""Tenant scoped repositories, one per aggregate."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, cast, func, literal, select, update
from sqlalchemy.types import Date

from agentic_db.models import (
    Agent,
    ApiKey,
    Approval,
    AuditLog,
    Chunk,
    Document,
    Embedding,
    Message,
    PromptVersion,
    Role,
    Run,
    RunStep,
    Thread,
    ToolCall,
    UsageEvent,
    User,
)
from agentic_db.repositories.base import TenantRepository
from agentic_schemas.enums import ApprovalStatus


class UserRepository(TenantRepository[User]):
    model = User

    async def get_by_email(self, email: str) -> User | None:
        return await self.one_or_none(func.lower(User.email) == email.lower())

    async def get_by_subject(self, subject: str) -> User | None:
        return await self.one_or_none(User.subject == subject)


class RoleRepository(TenantRepository[Role]):
    model = Role

    async def get_by_name(self, name: str) -> Role | None:
        return await self.one_or_none(Role.name == name)

    async def get_many(self, names: Sequence[str]) -> list[Role]:
        return await self.list(Role.name.in_(list(names))) if names else []


class ApiKeyRepository(TenantRepository[ApiKey]):
    model = ApiKey


class AuditLogRepository(TenantRepository[AuditLog]):
    model = AuditLog


class AgentRepository(TenantRepository[Agent]):
    model = Agent

    async def get_by_slug(self, slug: str) -> Agent | None:
        return await self.one_or_none(Agent.slug == slug)


class PromptVersionRepository(TenantRepository[PromptVersion]):
    model = PromptVersion

    async def active(self, name: str) -> PromptVersion | None:
        return await self.one_or_none(PromptVersion.name == name, PromptVersion.is_active)

    async def versions(self, name: str) -> list[PromptVersion]:
        return await self.list(PromptVersion.name == name, order_by=[PromptVersion.version.desc()])

    async def next_version(self, name: str) -> int:
        stmt = select(func.max(PromptVersion.version)).where(
            PromptVersion.tenant_id == self.tenant_id, PromptVersion.name == name
        )
        return int(await self.session.scalar(stmt) or 0) + 1

    async def deactivate_all(self, name: str) -> None:
        await self.session.execute(
            update(PromptVersion)
            .where(PromptVersion.tenant_id == self.tenant_id, PromptVersion.name == name)
            .values(is_active=False)
        )


class ThreadRepository(TenantRepository[Thread]):
    model = Thread


class MessageRepository(TenantRepository[Message]):
    model = Message

    async def for_thread(self, thread_id: UUID) -> list[Message]:
        return await self.list(Message.thread_id == thread_id, order_by=[Message.id])


class RunRepository(TenantRepository[Run]):
    model = Run

    async def get_by_idempotency_key(self, key: str) -> Run | None:
        return await self.one_or_none(Run.idempotency_key == key)

    async def lock(self, run_id: UUID) -> Run | None:
        """Load a run with ``SELECT ... FOR UPDATE`` to serialise state transitions."""
        stmt = self._select().where(Run.id == run_id).with_for_update()
        return (await self.session.scalars(stmt)).one_or_none()


class RunStepRepository(TenantRepository[RunStep]):
    model = RunStep

    async def for_run(self, run_id: UUID) -> list[RunStep]:
        return await self.list(RunStep.run_id == run_id, order_by=[RunStep.index])


class ToolCallRepository(TenantRepository[ToolCall]):
    model = ToolCall

    async def for_run(self, run_id: UUID) -> list[ToolCall]:
        return await self.list(ToolCall.run_id == run_id, order_by=[ToolCall.id])

    async def get_by_call_id(self, run_id: UUID, call_id: str) -> ToolCall | None:
        return await self.one_or_none(ToolCall.run_id == run_id, ToolCall.call_id == call_id)


class ApprovalRepository(TenantRepository[Approval]):
    model = Approval

    async def for_run(self, run_id: UUID) -> list[Approval]:
        return await self.list(Approval.run_id == run_id, order_by=[Approval.id])

    async def get_for_call(self, run_id: UUID, tool_call_id: str) -> Approval | None:
        return await self.one_or_none(
            Approval.run_id == run_id, Approval.tool_call_id == tool_call_id
        )

    async def pending_count(self, run_id: UUID) -> int:
        return await self.count(
            Approval.run_id == run_id, Approval.status == ApprovalStatus.PENDING
        )


class UsageEventRepository(TenantRepository[UsageEvent]):
    model = UsageEvent

    async def aggregate(
        self, start: datetime, end: datetime, group_by: str
    ) -> Sequence[Row[tuple[Any, int, int, int, Any]]]:
        """Totals between ``start`` and ``end`` grouped by day, model or user_id."""
        columns: dict[str, Any] = {
            "day": cast(UsageEvent.created_at, Date),
            "model": UsageEvent.model,
            "user_id": UsageEvent.user_id,
            "total": literal("total"),
        }
        key = columns[group_by].label("key")
        stmt = (
            select(
                key,
                func.count().label("requests"),
                func.coalesce(func.sum(UsageEvent.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(UsageEvent.output_tokens), 0).label("output_tokens"),
                func.coalesce(func.sum(UsageEvent.cost_usd), 0).label("cost_usd"),
            )
            .where(
                UsageEvent.tenant_id == self.tenant_id,
                UsageEvent.created_at >= start,
                UsageEvent.created_at < end,
            )
            .group_by(key)
            .order_by(key)
        )
        return (await self.session.execute(stmt)).all()


class DocumentRepository(TenantRepository[Document]):
    model = Document

    async def get_by_sha256(self, sha256: str) -> Document | None:
        return await self.one_or_none(Document.sha256 == sha256)

    async def read_content(self, document_id: UUID) -> bytes | None:
        stmt = select(Document.content).where(
            Document.tenant_id == self.tenant_id, Document.id == document_id
        )
        return await self.session.scalar(stmt)


class ChunkRepository(TenantRepository[Chunk]):
    model = Chunk

    async def delete_for_document(self, document_id: UUID) -> None:
        for chunk in await self.list(Chunk.document_id == document_id):
            await self.session.delete(chunk)
        await self.session.flush()


class EmbeddingRepository(TenantRepository[Embedding]):
    model = Embedding
