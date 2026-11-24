"""Agents, conversations and the durable record of every run."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agentic_db.base import (
    CreatedAtMixin,
    SoftDeleteMixin,
    TenantEntity,
    TimestampMixin,
)
from agentic_schemas.enums import (
    ApprovalStatus,
    MessageRole,
    RunMode,
    RunStatus,
    StepKind,
    StepStatus,
    ToolCallStatus,
    UsageKind,
)

DEFAULT_THREAD_TITLE = "New conversation"


class Agent(TimestampMixin, SoftDeleteMixin, TenantEntity):
    """A tenant's instance of an agent defined in code (``agentic_agents``)."""

    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)

    slug: Mapped[str] = mapped_column(String(63))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    #: Logical model name (default | fast | reasoning), resolved by the registry.
    model: Mapped[str] = mapped_column(String(32), default="default")
    tools: Mapped[list[str]] = mapped_column(default=list)
    prompt_name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(default=True)


class PromptVersion(CreatedAtMixin, TenantEntity):
    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("tenant_id", "name", "version"),)

    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    template: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class Thread(TimestampMixin, SoftDeleteMixin, TenantEntity):
    __tablename__ = "threads"
    __table_args__ = (Index("ix_threads_tenant_user", "tenant_id", "user_id"),)

    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="RESTRICT"))
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    title: Mapped[str] = mapped_column(String(200), default=DEFAULT_THREAD_TITLE)
    #: Rolling summary maintained by the summarising memory strategy.
    summary: Mapped[str | None] = mapped_column(Text, default=None)
    summary_message_count: Mapped[int] = mapped_column(default=0)

    agent: Mapped[Agent] = relationship(lazy="joined", innerjoin=True)

    @property
    def agent_slug(self) -> str:
        return self.agent.slug


class Run(TimestampMixin, TenantEntity):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key"),
        Index("ix_runs_thread", "thread_id"),
        Index("ix_runs_status_heartbeat", "status", "heartbeat_at"),
    )

    thread_id: Mapped[UUID] = mapped_column(ForeignKey("threads.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="RESTRICT"))
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[RunStatus] = mapped_column(default=RunStatus.QUEUED)
    mode: Mapped[RunMode] = mapped_column(default=RunMode.INLINE)
    error_code: Mapped[str | None] = mapped_column(String(100), default=None)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    output: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(default=Decimal(0))
    step_count: Mapped[int] = mapped_column(default=0)
    #: Permissions of the caller, frozen at creation, enforced on every tool call.
    permissions: Mapped[list[str]] = mapped_column(default=list)
    prompt_name: Mapped[str | None] = mapped_column(String(100), default=None)
    prompt_version: Mapped[int | None] = mapped_column(default=None)
    #: Rendered system prompt used for this run (audit and exact resume).
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    #: Frozen memory plan (window start and summary) used by every step of the run.
    memory_plan: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), default=None)
    idempotency_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(default=None)
    heartbeat_at: Mapped[datetime | None] = mapped_column(default=None)
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)

    @property
    def usage(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": float(self.cost_usd),
        }


class Message(CreatedAtMixin, TenantEntity):
    """One conversation turn. Ordered by ``id`` (UUIDv7, monotonic per writer)."""

    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_thread_id", "thread_id", "id"),)

    thread_id: Mapped[UUID] = mapped_column(ForeignKey("threads.id", ondelete="CASCADE"))
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), default=None
    )
    role: Mapped[MessageRole]
    content: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    tool_call_id: Mapped[str | None] = mapped_column(String(255), default=None)
    is_error: Mapped[bool] = mapped_column(default=False)
    #: Opaque provider state for faithful replay inside the producing run
    #: (for example Claude thinking blocks). Never shown to users.
    provider_data: Mapped[dict[str, Any] | None] = mapped_column(default=None)


class RunStep(TenantEntity):
    """One loop iteration. Model steps keep the full request and response for audit."""

    __tablename__ = "run_steps"
    __table_args__ = (UniqueConstraint("run_id", "index"),)

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    index: Mapped[int]
    kind: Mapped[StepKind]
    status: Mapped[StepStatus]
    provider: Mapped[str | None] = mapped_column(String(32), default=None)
    model: Mapped[str | None] = mapped_column(String(200), default=None)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(default=Decimal(0))
    latency_ms: Mapped[int] = mapped_column(default=0)
    request: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    response: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]


class ToolCall(CreatedAtMixin, TenantEntity):
    __tablename__ = "tool_calls"
    __table_args__ = (UniqueConstraint("run_id", "call_id"),)

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    step_index: Mapped[int | None] = mapped_column(default=None)
    #: Identifier assigned by the model provider; unique within a run.
    call_id: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(200))
    arguments: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[ToolCallStatus] = mapped_column(default=ToolCallStatus.PENDING)
    result: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    latency_ms: Mapped[int | None] = mapped_column(default=None)
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)


class Approval(TenantEntity):
    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("run_id", "tool_call_id"),
        Index("ix_approvals_tenant_status", "tenant_id", "status"),
    )

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    thread_id: Mapped[UUID] = mapped_column(ForeignKey("threads.id", ondelete="CASCADE"))
    #: Provider assigned tool call id (matches ``tool_calls.call_id``).
    tool_call_id: Mapped[str] = mapped_column(String(255))
    tool_name: Mapped[str] = mapped_column(String(200))
    arguments: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[ApprovalStatus] = mapped_column(default=ApprovalStatus.PENDING)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    requested_at: Mapped[datetime]
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    decided_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class UsageEvent(CreatedAtMixin, TenantEntity):
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_tenant_created", "tenant_id", "created_at"),)

    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), default=None
    )
    kind: Mapped[UsageKind]
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(200))
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(default=Decimal(0))
