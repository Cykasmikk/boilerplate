"""Request and response contracts for ``/api/v1``.

Pydantic models here are the single source of truth: FastAPI derives OpenAPI
from them and the TypeScript client is generated from that document.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from agentic_schemas.common import Schema
from agentic_schemas.enums import (
    ApprovalStatus,
    AuthMethod,
    DocumentStatus,
    MessageRole,
    RunMode,
    RunStatus,
    StepKind,
    StepStatus,
    ToolCallStatus,
)
from agentic_schemas.events import UsageTotals

Slug = Field(pattern=r"^[a-z][a-z0-9_-]{1,62}$")


# --------------------------------------------------------------------------- health
class HealthStatus(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, str] = Field(default_factory=dict)
    version: str | None = None


# --------------------------------------------------------------------------- auth
class AuthConfig(BaseModel):
    """Tells the login screen which sign in methods this deployment offers."""

    mode: Literal["dev", "oidc"]
    oidc_login_url: str | None = None
    provider_name: str | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int


class TenantOut(Schema):
    id: UUID
    slug: str
    name: str


class Me(BaseModel):
    """The authenticated principal as seen by the client."""

    user_id: UUID | None
    email: str | None
    display_name: str
    tenant: TenantOut
    roles: list[str]
    permissions: list[str]
    auth_method: AuthMethod
    csrf_token: str | None = None


# --------------------------------------------------------------------------- agents
class ToolOut(BaseModel):
    name: str
    description: str
    requires_approval: bool
    required_permission: str | None = None
    input_schema: dict[str, Any]


class AgentOut(Schema):
    id: UUID
    slug: str
    name: str
    description: str
    model: str
    tools: list[str]
    prompt_name: str
    is_active: bool


class PromptVersionOut(Schema):
    id: UUID
    name: str
    version: int
    template: str
    is_active: bool
    created_at: datetime


class PromptVersionCreate(BaseModel):
    template: str = Field(min_length=1, max_length=50_000)
    activate: bool = True


# --------------------------------------------------------------------------- threads
class ThreadCreate(BaseModel):
    agent: str = Slug
    title: str | None = Field(default=None, max_length=200)


class ThreadUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ThreadOut(Schema):
    id: UUID
    agent_id: UUID
    agent_slug: str
    title: str
    created_at: datetime
    updated_at: datetime


class ToolCallRef(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class MessageOut(Schema):
    id: UUID
    thread_id: UUID
    run_id: UUID | None
    role: MessageRole
    content: str
    tool_calls: list[ToolCallRef] = Field(default_factory=list)
    tool_call_id: str | None = None
    created_at: datetime


# --------------------------------------------------------------------------- runs
class RunCreate(BaseModel):
    content: str = Field(min_length=1, max_length=32_000)
    mode: RunMode | None = Field(
        default=None, description="inline or queued; omit to use the server default"
    )


class RunOut(Schema):
    id: UUID
    thread_id: UUID
    agent_id: UUID
    status: RunStatus
    mode: RunMode
    error_code: str | None
    error_message: str | None
    output: dict[str, Any] | None
    usage: UsageTotals
    step_count: int
    prompt_name: str | None
    prompt_version: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunStepOut(Schema):
    id: UUID
    index: int
    kind: StepKind
    status: StepStatus
    provider: str | None
    model: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int
    request: dict[str, Any] | None
    response: dict[str, Any] | None
    error: str | None
    started_at: datetime
    finished_at: datetime


class ToolCallOut(Schema):
    id: UUID
    step_index: int | None
    call_id: str
    name: str
    arguments: dict[str, Any]
    status: ToolCallStatus
    result: str | None
    error: str | None
    latency_ms: int | None
    started_at: datetime | None
    finished_at: datetime | None


class ApprovalOut(Schema):
    id: UUID
    run_id: UUID
    thread_id: UUID
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    status: ApprovalStatus
    reason: str | None
    requested_at: datetime
    decided_at: datetime | None
    decided_by: UUID | None


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=1000)


class RunTrace(BaseModel):
    run: RunOut
    steps: list[RunStepOut]
    tool_calls: list[ToolCallOut]
    approvals: list[ApprovalOut]


# --------------------------------------------------------------------------- documents
class DocumentOut(Schema):
    id: UUID
    filename: str
    title: str
    content_type: str
    size_bytes: int
    status: DocumentStatus
    error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)


class SearchHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    content: str
    score: float
    vector_rank: int | None = None
    text_rank: int | None = None


# --------------------------------------------------------------------------- usage
class UsageBucket(BaseModel):
    key: str
    label: str
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class UsageSummary(BaseModel):
    start: date
    end: date
    totals: UsageBucket
    by_day: list[UsageBucket]
    by_model: list[UsageBucket]
    by_user: list[UsageBucket]


# --------------------------------------------------------------------------- admin
class PermissionOut(Schema):
    name: str
    description: str


class RoleOut(Schema):
    id: UUID
    name: str
    description: str
    is_system: bool
    permissions: list[str]


class RoleCreate(BaseModel):
    name: str = Slug
    description: str = Field(default="", max_length=500)
    permissions: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    permissions: list[str] | None = None


class UserOut(Schema):
    id: UUID
    email: str
    display_name: str
    is_active: bool
    roles: list[str]
    created_at: datetime
    last_login_at: datetime | None


class UserUpdate(BaseModel):
    is_active: bool | None = None
    roles: list[str] | None = None


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: str = Slug
    expires_in_days: int | None = Field(default=90, ge=1, le=3650)


class ApiKeyOut(Schema):
    id: UUID
    name: str
    prefix: str
    role: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="The secret. Shown exactly once; only a hash is stored.")


class AuditLogOut(Schema):
    id: UUID
    actor_id: UUID | None
    actor_label: str
    action: str
    target_type: str
    target_id: str | None
    detail: dict[str, Any]
    created_at: datetime
