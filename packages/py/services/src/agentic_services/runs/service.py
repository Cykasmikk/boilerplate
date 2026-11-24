"""Threads, runs and approvals: the request side of agent execution."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement

from agentic_core.clock import utcnow
from agentic_core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableError,
)
from agentic_core.security import sha256_hex
from agentic_db.models import DEFAULT_THREAD_TITLE, Approval, Message, Run, Thread
from agentic_db.repositories.base import PageResult
from agentic_db.uow import UnitOfWork
from agentic_runtime.errors import GuardrailViolationError
from agentic_schemas.api import RunCreate, RunTrace
from agentic_schemas.common import PageParams
from agentic_schemas.enums import (
    ApprovalStatus,
    MessageRole,
    RunMode,
    RunStatus,
    ToolCallStatus,
)
from agentic_schemas.events import ApprovalResolved, RunCancelled
from agentic_services.audit import record_audit
from agentic_services.auth.principal import Principal
from agentic_services.context import AppContext
from agentic_services.prompts import PromptService
from agentic_services.ratelimit import RateLimiter
from agentic_services.runs.executor import RunExecutor

ACTIVE_STATUSES = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.AWAITING_APPROVAL)
_TITLE_LENGTH = 60


class RunService:
    def __init__(self, ctx: AppContext, uow: UnitOfWork, principal: Principal) -> None:
        self._ctx = ctx
        self._uow = uow
        self._principal = principal
        self._executor = RunExecutor(ctx)

    # --------------------------------------------------------------- threads
    def _owned(self) -> ColumnElement[bool]:
        # Conversations are private to their creator. API keys share the
        # tenant's key created threads (user_id is null for both).
        user_id = self._principal.user_id
        return Thread.user_id.is_(None) if user_id is None else Thread.user_id == user_id

    async def list_threads(self, params: PageParams) -> PageResult[Thread]:
        return await self._uow.threads.paginate(params, self._owned())

    async def get_thread(self, thread_id: UUID) -> Thread:
        thread = await self._uow.threads.one_or_none(Thread.id == thread_id, self._owned())
        if thread is None:
            raise NotFoundError(f"thread {thread_id} was not found")
        return thread

    async def create_thread(self, agent_slug: str, title: str | None) -> Thread:
        agent = await self._uow.agents.get_by_slug(agent_slug)
        if agent is None or not agent.is_active:
            raise NotFoundError(f"agent {agent_slug!r} was not found")
        thread = Thread(agent_id=agent.id, user_id=self._principal.user_id)
        if title:
            thread.title = title
        await self._uow.threads.add(thread)
        # Populate the relationship used by ThreadOut without another query.
        thread.agent = agent
        return thread

    async def rename_thread(self, thread_id: UUID, title: str) -> Thread:
        thread = await self.get_thread(thread_id)
        thread.title = title
        await self._uow.flush()
        await self._uow.session.refresh(thread)
        return thread

    async def delete_thread(self, thread_id: UUID) -> None:
        thread = await self.get_thread(thread_id)
        if await self._uow.runs.count(Run.thread_id == thread.id, Run.status.in_(ACTIVE_STATUSES)):
            raise ConflictError("cancel the active run before deleting this conversation")
        await self._uow.threads.delete(thread)

    async def messages(self, thread_id: UUID) -> list[Message]:
        thread = await self.get_thread(thread_id)
        return await self._uow.messages.for_thread(thread.id)

    # ------------------------------------------------------------------ runs
    async def create_run(
        self, thread_id: UUID, body: RunCreate, *, idempotency_key: str | None
    ) -> tuple[Run, bool]:
        """Create a run and schedule it. Returns ``(run, created)``.

        With an ``Idempotency-Key`` a retried request returns the original run
        instead of starting a second one.
        """
        principal = self._principal
        thread = await self.get_thread(thread_id)
        fingerprint = sha256_hex(f"{thread.id}:{body.model_dump_json()}".encode())
        if idempotency_key:
            existing = await self._uow.runs.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                if existing.idempotency_hash != fingerprint:
                    raise UnprocessableError(
                        "this Idempotency-Key was already used with a different request"
                    )
                return existing, False

        await RateLimiter(self._ctx.kv, enabled=self._ctx.settings.rate_limit_enabled).check(
            "runs",
            principal.rate_limit_identity,
            limit=self._ctx.settings.rate_limit_runs_per_minute,
        )
        if await self._uow.runs.count(Run.thread_id == thread.id, Run.status.in_(ACTIVE_STATUSES)):
            raise ConflictError("this conversation already has a run in progress")

        decision = self._ctx.guardrails.apply(body.content, "input")
        if decision.blocked:
            raise GuardrailViolationError(decision.reason or "the message was blocked")

        agent_row = await self._uow.agents.require(thread.agent_id)
        if not agent_row.is_active:
            raise ConflictError("this agent is disabled")
        agent = self._ctx.agents.require(agent_row.slug)
        prompt = await PromptService(self._uow, self._ctx.agents).resolve(agent, principal)
        mode = body.mode or RunMode(self._ctx.settings.run_default_mode)

        run = await self._uow.runs.add(
            Run(
                thread_id=thread.id,
                agent_id=agent_row.id,
                user_id=principal.user_id,
                status=RunStatus.QUEUED,
                mode=mode,
                permissions=sorted(principal.permissions),
                prompt_name=prompt.name,
                prompt_version=prompt.version,
                system_prompt=prompt.text,
                idempotency_key=idempotency_key,
                idempotency_hash=fingerprint if idempotency_key else None,
            )
        )
        await self._uow.messages.add(
            Message(
                thread_id=thread.id, run_id=run.id, role=MessageRole.USER, content=decision.text
            )
        )
        if thread.title == DEFAULT_THREAD_TITLE:
            thread.title = decision.text.strip().splitlines()[0][:_TITLE_LENGTH] or thread.title
        thread.updated_at = utcnow()

        tenant_id, run_id = principal.tenant_id, run.id
        self._uow.on_commit(lambda: self._executor.dispatch(tenant_id, run_id, mode))
        return run, True

    async def _visible_run(self, run_id: UUID, *, lock: bool = False) -> Run:
        run = await (self._uow.runs.lock(run_id) if lock else self._uow.runs.get(run_id))
        if run is None:
            raise NotFoundError(f"run {run_id} was not found")
        await self.get_thread(run.thread_id)  # enforces ownership
        return run

    async def get_run(self, run_id: UUID) -> Run:
        return await self._visible_run(run_id)

    async def list_runs(self, thread_id: UUID, params: PageParams) -> PageResult[Run]:
        thread = await self.get_thread(thread_id)
        return await self._uow.runs.paginate(params, Run.thread_id == thread.id)

    async def trace(self, run_id: UUID) -> RunTrace:
        run = await self._visible_run(run_id)
        return RunTrace.model_validate(
            {
                "run": run,
                "steps": await self._uow.run_steps.for_run(run.id),
                "tool_calls": await self._uow.tool_calls.for_run(run.id),
                "approvals": await self._uow.approvals.for_run(run.id),
            },
            from_attributes=True,
        )

    async def cancel_run(self, run_id: UUID) -> Run:
        run = await self._visible_run(run_id, lock=True)
        if run.status.is_terminal:
            return run
        now = utcnow()
        run.cancel_requested_at = now
        if run.status != RunStatus.RUNNING:
            # No executor is working on it, so finish the cancellation here.
            await self._close_run(run, now, "The run was cancelled.")
            run.status = RunStatus.CANCELLED
            run.finished_at = now
            events = self._ctx.events
            self._uow.on_commit(lambda: events.emit(RunCancelled(run_id=run_id)))
        # A running run notices the flag at its next checkpoint.
        await self._uow.flush()
        await self._uow.session.refresh(run)
        return run

    async def _close_run(self, run: Run, now: datetime, message: str) -> None:
        """Resolve pending approvals and answer open tool calls of a paused run."""
        for approval in await self._uow.approvals.for_run(run.id):
            if approval.status == ApprovalStatus.PENDING:
                approval.status = ApprovalStatus.REJECTED
                approval.reason = message
                approval.decided_at = now
        for call in await self._uow.tool_calls.for_run(run.id):
            if not call.status.is_resolved:
                call.status = ToolCallStatus.FAILED
                call.error = message
                call.finished_at = now
                await self._uow.messages.add(
                    Message(
                        thread_id=run.thread_id,
                        run_id=run.id,
                        role=MessageRole.TOOL,
                        content=message,
                        tool_call_id=call.call_id,
                        is_error=True,
                    )
                )

    # ------------------------------------------------------------- approvals
    async def list_approvals(
        self, params: PageParams, status: ApprovalStatus | None
    ) -> PageResult[Approval]:
        filters = [Approval.status == status] if status else []
        return await self._uow.approvals.paginate(params, *filters)

    async def decide_approval(
        self, approval_id: UUID, *, approve: bool, reason: str | None
    ) -> Approval:
        principal = self._principal
        approval = await self._uow.approvals.require(approval_id)
        run = await self._uow.runs.lock(approval.run_id)
        if run is None:
            raise NotFoundError(f"approval {approval_id} was not found")
        # Re read under the run lock: another reviewer may have decided meanwhile.
        await self._uow.session.refresh(approval)
        if approval.status != ApprovalStatus.PENDING:
            raise ConflictError(f"this approval was already {approval.status.value}")
        if run.status.is_terminal:
            raise ConflictError("the run has already finished")
        tool = self._ctx.tools.get(approval.tool_name)
        if tool and tool.required_permission and not principal.has(tool.required_permission):
            # Approving is acting: the reviewer needs the tool's own permission.
            raise PermissionDeniedError(
                f"approving this tool requires the '{tool.required_permission}' permission"
            )

        approval.status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        approval.reason = reason
        approval.decided_at = utcnow()
        approval.decided_by = principal.user_id
        await record_audit(
            self._uow,
            principal,
            "approval.approved" if approve else "approval.rejected",
            target_type="approval",
            target_id=str(approval.id),
            detail={"run_id": str(run.id), "tool": approval.tool_name, "reason": reason},
        )
        await self._uow.flush()

        events = self._ctx.events
        resolved = ApprovalResolved(
            run_id=run.id,
            approval_id=approval.id,
            tool_call_id=approval.tool_call_id,
            status=approval.status,
        )
        self._uow.on_commit(lambda: events.emit(resolved))
        if (
            run.status == RunStatus.AWAITING_APPROVAL
            and await self._uow.approvals.pending_count(run.id) == 0
        ):
            run.status = RunStatus.QUEUED
            tenant_id, run_id, mode = principal.tenant_id, run.id, run.mode
            self._uow.on_commit(lambda: self._executor.dispatch(tenant_id, run_id, mode))
        return approval
