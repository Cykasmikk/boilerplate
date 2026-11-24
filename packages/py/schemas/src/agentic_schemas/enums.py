"""Domain enumerations shared by the database, the runtime and the API."""

from __future__ import annotations

from enum import StrEnum


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED)


class RunMode(StrEnum):
    INLINE = "inline"
    QUEUED = "queued"


class StepKind(StrEnum):
    MODEL = "model"
    TOOLS = "tools"


class StepStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


class ToolCallStatus(StrEnum):
    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"

    @property
    def is_resolved(self) -> bool:
        return self in (
            ToolCallStatus.COMPLETED,
            ToolCallStatus.FAILED,
            ToolCallStatus.REJECTED,
        )


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class DocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class UsageKind(StrEnum):
    CHAT = "chat"
    EMBEDDING = "embedding"


class AuthMethod(StrEnum):
    SESSION = "session"
    BEARER = "bearer"
    API_KEY = "api_key"
