"""The agent loop.

::

    begin ─▶ ┌──────────────── load snapshot ◀───────────────┐
             │                                                │
             ├─ cancel requested? ───────────────▶ cancelled  │
             ├─ pending tool calls? ─▶ run tools ─┬───────────┤
             │                                    └▶ awaiting_approval (pause)
             ├─ last turn is a final answer? ────▶ completed  │
             ├─ budget exceeded? ────────────────▶ failed     │
             └─ call the model ───────────────────────────────┘

Each pass makes exactly one decision from persisted state and commits exactly
one step, so the loop can be stopped at any point and started again.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from opentelemetry.trace import SpanKind

from agentic_core.clock import utcnow
from agentic_core.errors import AppError
from agentic_core.ids import uuid7
from agentic_core.logging import bind_context, get_logger
from agentic_runtime.agent import AgentDefinition, RunLimits
from agentic_runtime.errors import (
    BudgetExceededError,
    GuardrailViolationError,
    InvalidOutputError,
    MaxStepsExceededError,
    ModelRefusalError,
    ProviderError,
    RunCancelledError,
)
from agentic_runtime.guardrails import GuardrailPipeline
from agentic_runtime.llm.route import ModelRoute
from agentic_runtime.llm.schema import parse_structured
from agentic_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    TextDelta,
    ToolCallRequest,
    Usage,
)
from agentic_runtime.memory import MemoryStrategy, WindowMemory, apply_plan
from agentic_runtime.state import (
    EventSink,
    MemoryPlan,
    ModelStep,
    RunSnapshot,
    RunStore,
    StoredMessage,
    ToolResult,
    ToolsStep,
)
from agentic_runtime.stream_extract import FieldStreamExtractor
from agentic_runtime.tools.base import Tool, ToolContext, ToolRegistry, run_tool
from agentic_runtime.tracing import genai_span
from agentic_schemas.enums import ApprovalStatus, RunStatus, StepKind, ToolCallStatus
from agentic_schemas.events import (
    ApprovalRequired,
    MessageCompleted,
    MessageDelta,
    RunCancelled,
    RunCompleted,
    RunFailed,
    RunStarted,
    StepCompleted,
    ToolCallCompleted,
    ToolCallStarted,
    UsageTotals,
)

log = get_logger(__name__)

_CANCEL_POLL_SECONDS = 1.0
_OUTPUT_REPAIR_ATTEMPTS = 2
_RESULT_PREVIEW_CHARS = 2000


@dataclass(frozen=True, slots=True)
class RunOutcome:
    status: RunStatus
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None


class AgentRunner:
    """Executes one run of one agent. Create a new instance per run."""

    def __init__(
        self,
        *,
        agent: AgentDefinition,
        model: ModelRoute,
        tools: ToolRegistry,
        store: RunStore,
        events: EventSink,
        limits: RunLimits,
        tool_context: ToolContext | None = None,
        guardrails: GuardrailPipeline | None = None,
        memory: MemoryStrategy | None = None,
        tool_timeout: float = 30.0,
        max_output_tokens: int = 16_000,
    ) -> None:
        self.agent = agent
        self._model = model
        self._tools = {tool.name: tool for tool in tools.select(agent.tools)}
        self._store = store
        self._events = events
        self._limits = limits.tightened(
            max_steps=agent.max_steps,
            max_tokens=agent.max_tokens,
            max_cost_usd=agent.max_cost_usd,
        )
        self._tool_context = tool_context or ToolContext()
        self._guardrails = guardrails or GuardrailPipeline()
        self._memory = memory or WindowMemory()
        self._tool_timeout = tool_timeout
        self._max_output_tokens = max_output_tokens
        self._last_cancel_check = 0.0

    # ------------------------------------------------------------------ run
    async def run(self, run_id: UUID) -> RunOutcome:
        with (
            bind_context(run_id=str(run_id), agent=self.agent.slug),
            genai_span(
                "invoke_agent",
                self.agent.slug,
                kind=SpanKind.INTERNAL,
                attributes={"gen_ai.agent.name": self.agent.slug, "agentic.run.id": str(run_id)},
            ),
        ):
            return await self._run(run_id)

    async def _run(self, run_id: UUID) -> RunOutcome:
        snapshot = await self._store.begin(run_id)
        await self._events.emit(
            RunStarted(run_id=run_id, agent=self.agent.slug, resumed=snapshot.step_count > 0)
        )
        try:
            plan = await self._memory_plan(run_id, snapshot)
            while True:
                await self._check_cancelled(run_id, force=True)
                snapshot = await self._store.load(run_id)
                pending = snapshot.pending_tool_calls()
                if pending:
                    waiting = await self._tools_step(run_id, snapshot, pending)
                    if waiting and await self._store.pause(run_id):
                        log.info("run_paused_for_approval")
                        return RunOutcome(RunStatus.AWAITING_APPROVAL)
                    continue
                if self._has_final_answer(snapshot, run_id):
                    return await self._complete(run_id, snapshot)
                self._check_budget(snapshot)
                await self._model_step(run_id, snapshot, plan)
        except RunCancelledError:
            await self._close_open_calls(run_id, "The run was cancelled before this tool ran.")
            await self._store.finish(run_id, RunStatus.CANCELLED)
            await self._events.emit(RunCancelled(run_id=run_id))
            log.info("run_cancelled")
            return RunOutcome(RunStatus.CANCELLED)
        except AppError as exc:
            return await self._fail(run_id, exc.code, exc.detail)
        except Exception:
            # Unknown failure: log the details, show the user a generic message.
            log.exception("run_crashed")
            return await self._fail(run_id, "internal_error", "The run failed unexpectedly.")

    # ------------------------------------------------------------- decisions
    def _has_final_answer(self, snapshot: RunSnapshot, run_id: UUID) -> bool:
        last = snapshot.messages[-1] if snapshot.messages else None
        return (
            isinstance(last, StoredMessage)
            and last.run_id == run_id
            and last.role.value == "assistant"
            and not last.tool_calls
        )

    def _check_budget(self, snapshot: RunSnapshot) -> None:
        limits = self._limits
        if snapshot.model_steps >= limits.max_steps:
            raise MaxStepsExceededError(f"the run reached its limit of {limits.max_steps} steps")
        if snapshot.usage.total_tokens >= limits.max_tokens:
            raise BudgetExceededError(f"the run used its budget of {limits.max_tokens} tokens")
        if snapshot.usage.cost_usd >= limits.max_cost_usd:
            raise BudgetExceededError(f"the run used its budget of ${limits.max_cost_usd:.2f}")

    async def _check_cancelled(self, run_id: UUID, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_cancel_check < _CANCEL_POLL_SECONDS:
            return
        self._last_cancel_check = now
        if await self._store.cancel_requested(run_id):
            raise RunCancelledError()

    async def _memory_plan(self, run_id: UUID, snapshot: RunSnapshot) -> MemoryPlan:
        if snapshot.memory_plan is not None:
            return snapshot.memory_plan
        plan = await self._memory.plan(
            snapshot.messages,
            previous_summary=snapshot.thread_summary,
            previous_summary_count=snapshot.thread_summary_count,
        )
        await self._store.save_memory_plan(run_id, plan)
        return plan

    # ------------------------------------------------------------ model step
    def _request(self, run_id: UUID, snapshot: RunSnapshot, plan: MemoryPlan) -> ChatRequest:
        messages: list[ChatMessage] = []
        for message in apply_plan(plan, snapshot.system_prompt, snapshot.messages):
            is_current = isinstance(message, StoredMessage) and message.run_id == run_id
            # Opaque provider state is replayed only inside the run that produced
            # it. Earlier runs are sent as plain text and tool calls, which keeps
            # this run's prefix stable no matter how those runs were executed.
            data = message.provider_data if is_current else None
            messages.append(
                ChatMessage(
                    role=message.role,
                    content=message.content,
                    tool_calls=message.tool_calls,
                    tool_call_id=message.tool_call_id,
                    is_error=message.is_error,
                    provider_data=data,
                )
            )
        output_model = self.agent.output_model
        return ChatRequest(
            messages=messages,
            tools=[tool.spec for tool in self._tools.values()],
            max_output_tokens=self._max_output_tokens,
            response_schema=output_model.model_json_schema() if output_model else None,
            response_schema_name=output_model.__name__ if output_model else "response",
        )

    async def _model_step(self, run_id: UUID, snapshot: RunSnapshot, plan: MemoryPlan) -> None:
        request = self._request(run_id, snapshot, plan)
        message_id = uuid7()
        started_at = utcnow()
        started = time.perf_counter()
        field = self.agent.output_text_field
        extractor = FieldStreamExtractor(field) if field else None

        response: ChatResponse | None = None
        async for event in self._model.stream(request):
            if isinstance(event, TextDelta):
                text = extractor.feed(event.text) if extractor else event.text
                if text:
                    await self._events.emit(
                        MessageDelta(run_id=run_id, message_id=message_id, delta=text)
                    )
                await self._check_cancelled(run_id)
            else:
                response = event.response
        if response is None:
            raise ProviderError("the model stream ended without a response", provider="unknown")
        if response.finish_reason == "refusal":
            raise ModelRefusalError("The model declined to respond to this request.")
        if response.finish_reason == "length" and response.tool_calls:
            raise ProviderError(
                "the model ran out of output tokens while writing a tool call",
                provider=response.provider,
            )

        usage = response.usage
        display = response.content
        output: dict[str, Any] | None = None
        if not response.tool_calls and self.agent.output_model is not None:
            parsed, response, usage = await self._structured(request, response)
            output = parsed.model_dump(mode="json")
            display = str(getattr(parsed, field or ""))

        if not response.tool_calls:
            decision = self._guardrails.apply(display, "output")
            if decision.blocked:
                raise GuardrailViolationError(decision.reason or "the answer was blocked")
            display = decision.text
            if output is not None and field:
                output[field] = display

        cost = self._model.cost(response.model, usage)
        step = ModelStep(
            index=snapshot.step_count,
            message_id=message_id,
            message=ChatMessage(
                role=response.to_message().role,
                content=display,
                tool_calls=response.tool_calls,
                provider_data=response.provider_data,
            ),
            provider=response.provider,
            model=response.model,
            usage=usage,
            cost_usd=cost,
            latency_ms=int((time.perf_counter() - started) * 1000),
            request=_audit_request(request, snapshot, plan, self._model.logical),
            response={
                "content": response.content,
                "tool_calls": [call.model_dump() for call in response.tool_calls],
                "finish_reason": response.finish_reason,
            },
            output=output,
            started_at=started_at,
        )
        await self._store.commit_model_step(run_id, step)
        if display:
            await self._events.emit(
                MessageCompleted(run_id=run_id, message_id=message_id, content=display)
            )
        await self._events.emit(
            StepCompleted(
                run_id=run_id,
                index=step.index,
                kind=StepKind.MODEL,
                usage=UsageTotals(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_usd=cost,
                ),
            )
        )

    async def _structured(
        self, request: ChatRequest, response: ChatResponse
    ) -> tuple[Any, ChatResponse, Usage]:
        """Validate the final answer, asking the model to repair it if needed."""
        model = self.agent.output_model
        assert model is not None
        usage = response.usage
        messages = list(request.messages)
        for attempt in range(_OUTPUT_REPAIR_ATTEMPTS + 1):
            try:
                return parse_structured(response.content, model), response, usage
            except InvalidOutputError as exc:
                if attempt == _OUTPUT_REPAIR_ATTEMPTS:
                    raise
                log.info("structured_output_repair", attempt=attempt + 1, error=exc.detail)
                messages += [
                    response.to_message(),
                    ChatMessage.user(
                        f"Your previous reply was rejected: {exc.detail}. Reply again with only "
                        "the JSON object that matches the required schema."
                    ),
                ]
                response = await self._model.complete(
                    request.model_copy(update={"messages": messages})
                )
                usage = usage + response.usage
        raise AssertionError("unreachable")

    # ------------------------------------------------------------ tools step
    async def _tools_step(
        self, run_id: UUID, snapshot: RunSnapshot, pending: Sequence[ToolCallRequest]
    ) -> bool:
        """Execute what can run now. Returns True if the run must pause for approval."""
        started_at = utcnow()
        started = time.perf_counter()
        waiting = False
        for call in pending:
            tool = self._tools.get(call.name)
            if tool is None:
                await self._resolve(
                    run_id,
                    call,
                    ToolCallStatus.FAILED,
                    f"Unknown tool '{call.name}'. Available tools: {', '.join(self._tools) or 'none'}.",
                )
                continue
            if tool.requires_approval:
                approval = snapshot.approvals.get(call.id)
                if approval is None:
                    approval, created = await self._store.ensure_approval(run_id, call)
                    if created:
                        await self._events.emit(
                            ApprovalRequired(
                                run_id=run_id,
                                approval_id=approval.id,
                                tool_call_id=call.id,
                                name=call.name,
                                arguments=call.arguments,
                            )
                        )
                if approval.status == ApprovalStatus.PENDING:
                    waiting = True
                    continue
                if approval.status == ApprovalStatus.REJECTED:
                    reason = f" Reason: {approval.reason}" if approval.reason else ""
                    await self._resolve(
                        run_id,
                        call,
                        ToolCallStatus.REJECTED,
                        f"A human reviewer rejected this tool call.{reason} Do not retry it; "
                        "continue without it.",
                    )
                    continue
            state = snapshot.tool_calls.get(call.id)
            if state is not None and state.status == ToolCallStatus.RUNNING and not tool.idempotent:
                # The process died while this side effecting tool was in flight.
                await self._resolve(
                    run_id,
                    call,
                    ToolCallStatus.FAILED,
                    "The tool was interrupted by a restart and was not retried because it is "
                    "not idempotent. Its effect is unknown.",
                )
                continue
            await self._execute(run_id, tool, call)
            await self._check_cancelled(run_id, force=True)
        if waiting:
            return True
        step = ToolsStep(
            index=snapshot.step_count,
            call_ids=[call.id for call in pending],
            latency_ms=int((time.perf_counter() - started) * 1000),
            started_at=started_at,
        )
        await self._store.commit_tools_step(run_id, step)
        await self._events.emit(
            StepCompleted(run_id=run_id, index=step.index, kind=StepKind.TOOLS, usage=UsageTotals())
        )
        return False

    async def _execute(self, run_id: UUID, tool: Tool, call: ToolCallRequest) -> None:
        await self._store.mark_tool_running(run_id, call.id)
        await self._events.emit(
            ToolCallStarted(
                run_id=run_id, tool_call_id=call.id, name=call.name, arguments=call.arguments
            )
        )
        started_at = utcnow()
        started = time.perf_counter()
        with genai_span(
            "execute_tool",
            tool.name,
            kind=SpanKind.INTERNAL,
            attributes={"gen_ai.tool.name": tool.name, "gen_ai.tool.call.id": call.id},
        ) as span:
            outcome = await run_tool(
                tool, call.arguments, self._tool_context, default_timeout=self._tool_timeout
            )
            if outcome.is_error:
                span.set_attribute("error.type", "tool_error")
        decision = self._guardrails.apply(outcome.content, "tool_output")
        await self._resolve(
            run_id,
            call,
            ToolCallStatus.FAILED if outcome.is_error else ToolCallStatus.COMPLETED,
            decision.text,
            latency_ms=int((time.perf_counter() - started) * 1000),
            started_at=started_at,
        )

    async def _resolve(
        self,
        run_id: UUID,
        call: ToolCallRequest,
        status: ToolCallStatus,
        content: str,
        *,
        latency_ms: int = 0,
        started_at: Any = None,
    ) -> None:
        result = ToolResult(
            call_id=call.id,
            name=call.name,
            content=content,
            status=status,
            latency_ms=latency_ms,
            started_at=started_at or utcnow(),
        )
        await self._store.commit_tool_result(run_id, result)
        await self._events.emit(
            ToolCallCompleted(
                run_id=run_id,
                tool_call_id=call.id,
                name=call.name,
                status=status,
                result=content[:_RESULT_PREVIEW_CHARS],
                latency_ms=latency_ms,
            )
        )

    # -------------------------------------------------------------- endings
    async def _complete(self, run_id: UUID, snapshot: RunSnapshot) -> RunOutcome:
        await self._store.finish(run_id, RunStatus.COMPLETED)
        await self._events.emit(
            RunCompleted(run_id=run_id, output=snapshot.output, usage=snapshot.usage)
        )
        log.info(
            "run_completed",
            steps=snapshot.step_count,
            tokens=snapshot.usage.total_tokens,
            cost_usd=round(snapshot.usage.cost_usd, 6),
        )
        return RunOutcome(RunStatus.COMPLETED, output=snapshot.output)

    async def _fail(self, run_id: UUID, code: str, message: str) -> RunOutcome:
        await self._close_open_calls(run_id, "The run ended before this tool ran.")
        await self._store.finish(run_id, RunStatus.FAILED, error_code=code, error_message=message)
        await self._events.emit(RunFailed(run_id=run_id, error_code=code, message=message))
        log.warning("run_failed", error_code=code, error=message)
        return RunOutcome(RunStatus.FAILED, error_code=code, error_message=message)

    async def _close_open_calls(self, run_id: UUID, message: str) -> None:
        """Answer dangling tool calls so the thread stays valid for the next run.

        Providers reject a history in which a tool call has no result.
        """
        try:
            snapshot = await self._store.load(run_id)
            for call in snapshot.pending_tool_calls():
                await self._resolve(run_id, call, ToolCallStatus.FAILED, message)
        except Exception:
            log.exception("close_open_calls_failed")


def _audit_request(
    request: ChatRequest, snapshot: RunSnapshot, plan: MemoryPlan, logical: str
) -> dict[str, Any]:
    """What was sent, as references to immutable rows rather than copies.

    The exact input can be rebuilt from ``runs.system_prompt``, the listed
    messages and the memory summary, without storing the history once per step.
    """
    visible = apply_plan(plan, "", snapshot.messages)
    return {
        "logical_model": logical,
        "message_ids": [str(m.id) for m in visible if isinstance(m, StoredMessage)],
        "memory_summary": plan.summary,
        "tools": [tool.name for tool in request.tools],
        "max_output_tokens": request.max_output_tokens,
        "response_schema": request.response_schema_name if request.response_schema else None,
    }
