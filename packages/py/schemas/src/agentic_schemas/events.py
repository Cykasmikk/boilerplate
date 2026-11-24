"""Typed run events.

These models are the wire format of the Server Sent Events stream and are
exported through OpenAPI, so the frontend receives a discriminated union on
``type``. The runtime emits them; the API relays them unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from agentic_schemas.enums import ApprovalStatus, StepKind, ToolCallStatus


def _now() -> datetime:
    return datetime.now(UTC)


class UsageTotals(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    timestamp: datetime = Field(default_factory=_now)


class RunStarted(_Event):
    type: Literal["run.started"] = "run.started"
    agent: str
    resumed: bool = False


class MessageDelta(_Event):
    type: Literal["message.delta"] = "message.delta"
    message_id: UUID
    delta: str


class MessageCompleted(_Event):
    type: Literal["message.completed"] = "message.completed"
    message_id: UUID
    content: str


class ToolCallStarted(_Event):
    type: Literal["tool_call.started"] = "tool_call.started"
    tool_call_id: str
    name: str
    arguments: dict[str, Any]


class ToolCallCompleted(_Event):
    type: Literal["tool_call.completed"] = "tool_call.completed"
    tool_call_id: str
    name: str
    status: ToolCallStatus
    result: str
    latency_ms: int


class ApprovalRequired(_Event):
    type: Literal["approval.required"] = "approval.required"
    approval_id: UUID
    tool_call_id: str
    name: str
    arguments: dict[str, Any]


class ApprovalResolved(_Event):
    type: Literal["approval.resolved"] = "approval.resolved"
    approval_id: UUID
    tool_call_id: str
    status: ApprovalStatus


class StepCompleted(_Event):
    type: Literal["step.completed"] = "step.completed"
    index: int
    kind: StepKind
    usage: UsageTotals


class RunCompleted(_Event):
    type: Literal["run.completed"] = "run.completed"
    output: dict[str, Any] | None = None
    usage: UsageTotals


class RunFailed(_Event):
    type: Literal["run.failed"] = "run.failed"
    error_code: str
    message: str


class RunCancelled(_Event):
    type: Literal["run.cancelled"] = "run.cancelled"


RunEvent = Annotated[
    RunStarted
    | MessageDelta
    | MessageCompleted
    | ToolCallStarted
    | ToolCallCompleted
    | ApprovalRequired
    | ApprovalResolved
    | StepCompleted
    | RunCompleted
    | RunFailed
    | RunCancelled,
    Field(discriminator="type"),
]

run_event_adapter: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)

#: Events after which no further events are emitted until the run is resumed.
TERMINAL_EVENT_TYPES = frozenset({"run.completed", "run.failed", "run.cancelled"})
#: Events that end one execution segment (the stream stays open across them).
PAUSE_EVENT_TYPES = frozenset({"approval.required"})
