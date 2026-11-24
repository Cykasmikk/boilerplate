"""In memory :class:`RunStore` for unit tests and evals.

It has the same observable semantics as the SQL store in ``agentic_services``,
including surviving a simulated crash: state lives on the store object, so a
new ``AgentRunner`` pointed at the same store resumes the run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from agentic_core.errors import NotFoundError
from agentic_core.ids import uuid7
from agentic_runtime.llm.types import ChatMessage, ToolCallRequest
from agentic_runtime.state import (
    ApprovalState,
    MemoryPlan,
    ModelStep,
    RunSnapshot,
    StoredMessage,
    ToolCallState,
    ToolResult,
    ToolsStep,
)
from agentic_schemas.enums import ApprovalStatus, RunStatus, ToolCallStatus
from agentic_schemas.events import UsageTotals


@dataclass
class _Run:
    snapshot: RunSnapshot
    cancel: bool = False
    error_code: str | None = None
    error_message: str | None = None
    model_steps: list[ModelStep] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    tools_steps: list[ToolsStep] = field(default_factory=list)


class InMemoryRunStore:
    def __init__(self) -> None:
        self._runs: dict[UUID, _Run] = {}

    # ------------------------------------------------------------- test API
    def create_run(
        self,
        user_message: str,
        *,
        system_prompt: str = "",
        history: list[ChatMessage] | None = None,
    ) -> UUID:
        run_id = uuid7()
        messages = [StoredMessage(**message.model_dump()) for message in history or []]
        messages.append(StoredMessage(**ChatMessage.user(user_message).model_dump(), run_id=run_id))
        self._runs[run_id] = _Run(
            RunSnapshot(
                run_id=run_id,
                status=RunStatus.QUEUED,
                system_prompt=system_prompt,
                messages=messages,
            )
        )
        return run_id

    def request_cancel(self, run_id: UUID) -> None:
        self._run(run_id).cancel = True

    def decide(
        self, run_id: UUID, call_id: str, *, approve: bool, reason: str | None = None
    ) -> None:
        run = self._run(run_id)
        approval = run.snapshot.approvals[call_id]
        run.snapshot.approvals[call_id] = approval.model_copy(
            update={
                "status": ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED,
                "reason": reason,
            }
        )
        if not any(a.status == ApprovalStatus.PENDING for a in run.snapshot.approvals.values()):
            run.snapshot.status = RunStatus.QUEUED

    def record(self, run_id: UUID) -> _Run:
        return self._run(run_id)

    def _run(self, run_id: UUID) -> _Run:
        try:
            return self._runs[run_id]
        except KeyError:
            raise NotFoundError(f"run {run_id} was not found") from None

    # ------------------------------------------------------------- RunStore
    async def begin(self, run_id: UUID) -> RunSnapshot:
        run = self._run(run_id)
        run.snapshot.status = RunStatus.RUNNING
        return run.snapshot.model_copy(deep=True)

    async def load(self, run_id: UUID) -> RunSnapshot:
        return self._run(run_id).snapshot.model_copy(deep=True)

    async def cancel_requested(self, run_id: UUID) -> bool:
        return self._run(run_id).cancel

    async def save_memory_plan(self, run_id: UUID, plan: MemoryPlan) -> None:
        snapshot = self._run(run_id).snapshot
        snapshot.memory_plan = plan
        if plan.summary is not None:
            snapshot.thread_summary = plan.summary
            snapshot.thread_summary_count = plan.summarized_count

    async def commit_model_step(self, run_id: UUID, step: ModelStep) -> None:
        run = self._run(run_id)
        snapshot = run.snapshot
        snapshot.messages.append(
            StoredMessage(**step.message.model_dump(), id=step.message_id, run_id=run_id)
        )
        for call in step.message.tool_calls:
            snapshot.tool_calls[call.id] = ToolCallState(
                call_id=call.id, name=call.name, status=ToolCallStatus.PENDING
            )
        snapshot.step_count += 1
        snapshot.model_steps += 1
        snapshot.usage = UsageTotals(
            input_tokens=snapshot.usage.input_tokens + step.usage.input_tokens,
            output_tokens=snapshot.usage.output_tokens + step.usage.output_tokens,
            cost_usd=snapshot.usage.cost_usd + step.cost_usd,
        )
        if step.output is not None:
            snapshot.output = step.output
        run.model_steps.append(step)

    async def mark_tool_running(self, run_id: UUID, call_id: str) -> None:
        state = self._run(run_id).snapshot.tool_calls[call_id]
        state.status = ToolCallStatus.RUNNING

    async def commit_tool_result(self, run_id: UUID, result: ToolResult) -> None:
        run = self._run(run_id)
        run.snapshot.messages.append(
            StoredMessage(
                **ChatMessage.tool(
                    result.call_id, result.content, is_error=result.is_error
                ).model_dump(),
                run_id=run_id,
            )
        )
        run.snapshot.tool_calls[result.call_id] = ToolCallState(
            call_id=result.call_id, name=result.name, status=result.status
        )
        run.tool_results.append(result)

    async def commit_tools_step(self, run_id: UUID, step: ToolsStep) -> None:
        run = self._run(run_id)
        run.snapshot.step_count += 1
        run.tools_steps.append(step)

    async def ensure_approval(
        self, run_id: UUID, call: ToolCallRequest
    ) -> tuple[ApprovalState, bool]:
        snapshot = self._run(run_id).snapshot
        existing = snapshot.approvals.get(call.id)
        if existing is not None:
            return existing, False
        approval = ApprovalState(id=uuid7(), call_id=call.id, status=ApprovalStatus.PENDING)
        snapshot.approvals[call.id] = approval
        snapshot.tool_calls[call.id] = ToolCallState(
            call_id=call.id, name=call.name, status=ToolCallStatus.AWAITING_APPROVAL
        )
        return approval, True

    async def pause(self, run_id: UUID) -> bool:
        snapshot = self._run(run_id).snapshot
        if not any(a.status == ApprovalStatus.PENDING for a in snapshot.approvals.values()):
            return False
        snapshot.status = RunStatus.AWAITING_APPROVAL
        return True

    async def finish(
        self,
        run_id: UUID,
        status: RunStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        run = self._run(run_id)
        run.snapshot.status = status
        run.error_code = error_code
        run.error_message = error_message
