"""Run state and the persistence contract of the loop.

The loop is stateless between steps: on every iteration it loads a
:class:`RunSnapshot` and decides what to do next purely from persisted
history. That is what makes a run resumable after a crash: start the loop again
and it continues from the last committed step.

:class:`RunStore` methods are the *transaction boundaries*. Each ``commit_*``
call must be atomic, so a crash can only ever happen between steps, never in
the middle of one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from agentic_core.clock import utcnow
from agentic_core.ids import uuid7
from agentic_runtime.llm.types import ChatMessage, ToolCallRequest, Usage
from agentic_schemas.enums import ApprovalStatus, MessageRole, RunStatus, ToolCallStatus
from agentic_schemas.events import RunEvent, UsageTotals


class StoredMessage(ChatMessage):
    id: UUID = Field(default_factory=uuid7)
    run_id: UUID | None = None


class ToolCallState(BaseModel):
    call_id: str
    name: str
    status: ToolCallStatus


class ApprovalState(BaseModel):
    id: UUID
    call_id: str
    status: ApprovalStatus
    reason: str | None = None


class MemoryPlan(BaseModel):
    """Which part of the thread a run sends to the model.

    Decided once at the start of a run and then frozen, so every step of the
    run sends an identical prefix plus appended messages. Providers that bind
    reasoning state to the conversation prefix (and prompt caches) rely on it.
    """

    first_message_id: UUID | None = None
    summary: str | None = None
    summarized_count: int = 0


class RunSnapshot(BaseModel):
    run_id: UUID
    status: RunStatus
    system_prompt: str
    #: The whole thread in order, including this run's messages.
    messages: list[StoredMessage]
    #: Number of committed steps (model and tools); the next step's index.
    step_count: int = 0
    #: Number of committed model steps; compared with ``max_steps``.
    model_steps: int = 0
    usage: UsageTotals = Field(default_factory=UsageTotals)
    tool_calls: dict[str, ToolCallState] = Field(default_factory=dict)
    approvals: dict[str, ApprovalState] = Field(default_factory=dict)
    memory_plan: MemoryPlan | None = None
    thread_summary: str | None = None
    thread_summary_count: int = 0
    output: dict[str, Any] | None = None

    def pending_tool_calls(self) -> list[ToolCallRequest]:
        """Tool calls of the latest assistant turn that have no result yet."""
        for index in range(len(self.messages) - 1, -1, -1):
            message = self.messages[index]
            if message.role == MessageRole.USER:
                return []
            if message.role == MessageRole.ASSISTANT:
                answered = {m.tool_call_id for m in self.messages[index + 1 :]}
                return [call for call in message.tool_calls if call.id not in answered]
        return []


class ModelStep(BaseModel):
    """Everything produced by one model call, committed atomically."""

    index: int
    message_id: UUID
    message: ChatMessage
    provider: str
    model: str
    usage: Usage
    cost_usd: float
    latency_ms: int
    #: Audit record of what was sent (references to immutable rows, not copies).
    request: dict[str, Any]
    #: Audit record of what came back, verbatim.
    response: dict[str, Any]
    #: Validated structured output when this step produced the final answer.
    output: dict[str, Any] | None = None
    started_at: datetime
    finished_at: datetime = Field(default_factory=utcnow)


class ToolResult(BaseModel):
    call_id: str
    name: str
    content: str
    status: ToolCallStatus
    latency_ms: int = 0
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime = Field(default_factory=utcnow)

    @property
    def is_error(self) -> bool:
        return self.status != ToolCallStatus.COMPLETED


class ToolsStep(BaseModel):
    index: int
    call_ids: list[str]
    latency_ms: int
    started_at: datetime
    finished_at: datetime = Field(default_factory=utcnow)


class RunStore(Protocol):
    async def begin(self, run_id: UUID) -> RunSnapshot:
        """Mark the run as running and return its current state."""
        ...

    async def load(self, run_id: UUID) -> RunSnapshot: ...

    async def cancel_requested(self, run_id: UUID) -> bool: ...

    async def save_memory_plan(self, run_id: UUID, plan: MemoryPlan) -> None: ...

    async def commit_model_step(self, run_id: UUID, step: ModelStep) -> None:
        """Persist the assistant message, its tool calls, the step and usage."""
        ...

    async def mark_tool_running(self, run_id: UUID, call_id: str) -> None: ...

    async def commit_tool_result(self, run_id: UUID, result: ToolResult) -> None:
        """Persist the tool message and the final state of the tool call."""
        ...

    async def commit_tools_step(self, run_id: UUID, step: ToolsStep) -> None: ...

    async def ensure_approval(
        self, run_id: UUID, call: ToolCallRequest
    ) -> tuple[ApprovalState, bool]:
        """Return the approval for ``call``, creating it if needed.

        The boolean is true when this call created it.
        """
        ...

    async def pause(self, run_id: UUID) -> bool:
        """Move the run to ``awaiting_approval`` if an approval is still pending.

        Returns False when every approval was decided in the meantime; the loop
        then simply continues. Implementations must make this check and the
        status change atomic with respect to recording a decision.
        """
        ...

    async def finish(
        self,
        run_id: UUID,
        status: RunStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None: ...


class EventSink(Protocol):
    async def emit(self, event: RunEvent) -> None: ...


class ListEventSink:
    """Collects events in memory (tests, evals)."""

    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    async def emit(self, event: RunEvent) -> None:
        self.events.append(event)

    def types(self) -> list[str]:
        return [event.type for event in self.events]


class NullEventSink:
    async def emit(self, event: RunEvent) -> None:
        return None
