"""Postgres implementation of the runtime's :class:`RunStore`.

Each method is one transaction (one unit of work), which is the atomicity the
loop relies on for crash recovery. All access is tenant scoped.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from agentic_core.clock import utcnow
from agentic_core.errors import ConflictError
from agentic_db.models import Approval, Message, Run, RunStep, ToolCall, UsageEvent
from agentic_db.uow import Database, UnitOfWork
from agentic_runtime.llm.types import ToolCallRequest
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
from agentic_schemas.enums import (
    ApprovalStatus,
    MessageRole,
    RunStatus,
    StepKind,
    StepStatus,
    ToolCallStatus,
    UsageKind,
)
from agentic_schemas.events import UsageTotals


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 8)))


class SqlRunStore:
    def __init__(self, database: Database, tenant_id: UUID) -> None:
        self._database = database
        self._tenant_id = tenant_id

    # -------------------------------------------------------------- loading
    async def begin(self, run_id: UUID) -> RunSnapshot:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            if run.status.is_terminal:
                raise ConflictError(f"run {run_id} already finished as {run.status.value}")
            now = utcnow()
            run.status = RunStatus.RUNNING
            run.started_at = run.started_at or now
            run.heartbeat_at = now
            return await self._snapshot(uow, run)

    async def load(self, run_id: UUID) -> RunSnapshot:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            return await self._snapshot(uow, await uow.runs.require(run_id))

    async def _locked(self, uow: UnitOfWork, run_id: UUID) -> Run:
        run = await uow.runs.lock(run_id)
        if run is None:
            raise ConflictError(f"run {run_id} does not exist")
        return run

    async def _snapshot(self, uow: UnitOfWork, run: Run) -> RunSnapshot:
        thread = await uow.threads.require(run.thread_id)
        steps = await uow.run_steps.for_run(run.id)
        return RunSnapshot(
            run_id=run.id,
            status=run.status,
            system_prompt=run.system_prompt,
            messages=[
                StoredMessage(
                    id=message.id,
                    run_id=message.run_id,
                    role=message.role,
                    content=message.content,
                    tool_calls=[ToolCallRequest.model_validate(c) for c in message.tool_calls],
                    tool_call_id=message.tool_call_id,
                    is_error=message.is_error,
                    provider_data=message.provider_data,
                )
                for message in await uow.messages.for_thread(run.thread_id)
            ],
            step_count=run.step_count,
            model_steps=sum(1 for step in steps if step.kind == StepKind.MODEL),
            usage=UsageTotals.model_validate(run.usage),
            tool_calls={
                call.call_id: ToolCallState(
                    call_id=call.call_id, name=call.name, status=call.status
                )
                for call in await uow.tool_calls.for_run(run.id)
            },
            approvals={
                approval.tool_call_id: ApprovalState(
                    id=approval.id,
                    call_id=approval.tool_call_id,
                    status=approval.status,
                    reason=approval.reason,
                )
                for approval in await uow.approvals.for_run(run.id)
            },
            memory_plan=MemoryPlan.model_validate(run.memory_plan) if run.memory_plan else None,
            thread_summary=thread.summary,
            thread_summary_count=thread.summary_message_count,
            output=run.output,
        )

    async def cancel_requested(self, run_id: UUID) -> bool:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await uow.runs.require(run_id)
            return run.cancel_requested_at is not None

    async def heartbeat(self, run_id: UUID) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await uow.runs.get(run_id)
            if run is not None and run.status == RunStatus.RUNNING:
                run.heartbeat_at = utcnow()

    # --------------------------------------------------------------- writes
    async def save_memory_plan(self, run_id: UUID, plan: MemoryPlan) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            run.memory_plan = plan.model_dump(mode="json")
            if plan.summary is not None:
                thread = await uow.threads.require(run.thread_id)
                thread.summary = plan.summary
                thread.summary_message_count = plan.summarized_count

    async def commit_model_step(self, run_id: UUID, step: ModelStep) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            await uow.messages.add(
                Message(
                    id=step.message_id,
                    thread_id=run.thread_id,
                    run_id=run.id,
                    role=MessageRole.ASSISTANT,
                    content=step.message.content,
                    tool_calls=[call.model_dump() for call in step.message.tool_calls],
                    provider_data=step.message.provider_data,
                )
            )
            for call in step.message.tool_calls:
                await uow.tool_calls.add(
                    ToolCall(
                        run_id=run.id,
                        step_index=step.index,
                        call_id=call.id,
                        name=call.name,
                        arguments=call.arguments,
                        status=ToolCallStatus.PENDING,
                    )
                )
            await uow.run_steps.add(
                RunStep(
                    run_id=run.id,
                    index=step.index,
                    kind=StepKind.MODEL,
                    status=StepStatus.COMPLETED,
                    provider=step.provider,
                    model=step.model,
                    input_tokens=step.usage.input_tokens,
                    output_tokens=step.usage.output_tokens,
                    cost_usd=_money(step.cost_usd),
                    latency_ms=step.latency_ms,
                    request=step.request,
                    response=step.response,
                    started_at=step.started_at,
                    finished_at=step.finished_at,
                )
            )
            await uow.usage_events.add(
                UsageEvent(
                    user_id=run.user_id,
                    run_id=run.id,
                    kind=UsageKind.CHAT,
                    provider=step.provider,
                    model=step.model,
                    input_tokens=step.usage.input_tokens,
                    output_tokens=step.usage.output_tokens,
                    cost_usd=_money(step.cost_usd),
                )
            )
            run.step_count += 1
            run.input_tokens += step.usage.input_tokens
            run.output_tokens += step.usage.output_tokens
            run.cost_usd += _money(step.cost_usd)
            run.heartbeat_at = utcnow()
            if step.output is not None:
                run.output = step.output

    async def mark_tool_running(self, run_id: UUID, call_id: str) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            call = await uow.tool_calls.get_by_call_id(run_id, call_id)
            if call is not None:
                call.status = ToolCallStatus.RUNNING
                call.started_at = utcnow()

    async def commit_tool_result(self, run_id: UUID, result: ToolResult) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            await uow.messages.add(
                Message(
                    thread_id=run.thread_id,
                    run_id=run.id,
                    role=MessageRole.TOOL,
                    content=result.content,
                    tool_call_id=result.call_id,
                    is_error=result.is_error,
                )
            )
            call = await uow.tool_calls.get_by_call_id(run_id, result.call_id)
            if call is not None:
                call.status = result.status
                call.result = result.content
                call.error = result.content if result.is_error else None
                call.latency_ms = result.latency_ms
                call.started_at = call.started_at or result.started_at
                call.finished_at = result.finished_at
            run.heartbeat_at = utcnow()

    async def commit_tools_step(self, run_id: UUID, step: ToolsStep) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            await uow.run_steps.add(
                RunStep(
                    run_id=run.id,
                    index=step.index,
                    kind=StepKind.TOOLS,
                    status=StepStatus.COMPLETED,
                    latency_ms=step.latency_ms,
                    request={"tool_call_ids": step.call_ids},
                    started_at=step.started_at,
                    finished_at=step.finished_at,
                )
            )
            run.step_count += 1

    async def ensure_approval(
        self, run_id: UUID, call: ToolCallRequest
    ) -> tuple[ApprovalState, bool]:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            approval = await uow.approvals.get_for_call(run_id, call.id)
            created = approval is None
            if approval is None:
                approval = await uow.approvals.add(
                    Approval(
                        run_id=run.id,
                        thread_id=run.thread_id,
                        tool_call_id=call.id,
                        tool_name=call.name,
                        arguments=call.arguments,
                        status=ApprovalStatus.PENDING,
                        requested_at=utcnow(),
                    )
                )
                row = await uow.tool_calls.get_by_call_id(run_id, call.id)
                if row is not None:
                    row.status = ToolCallStatus.AWAITING_APPROVAL
            return (
                ApprovalState(
                    id=approval.id,
                    call_id=approval.tool_call_id,
                    status=approval.status,
                    reason=approval.reason,
                ),
                created,
            )

    async def pause(self, run_id: UUID) -> bool:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            # The row lock serialises this with RunService.decide_approval: a
            # decision either lands first (nothing pending, keep running) or
            # finds the run paused and re dispatches it.
            run = await self._locked(uow, run_id)
            if await uow.approvals.pending_count(run_id) == 0:
                return False
            run.status = RunStatus.AWAITING_APPROVAL
            return True

    async def finish(
        self,
        run_id: UUID,
        status: RunStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        async with self._database.unit_of_work(self._tenant_id) as uow:
            run = await self._locked(uow, run_id)
            run.status = status
            run.error_code = error_code
            run.error_message = error_message
            run.finished_at = utcnow()
