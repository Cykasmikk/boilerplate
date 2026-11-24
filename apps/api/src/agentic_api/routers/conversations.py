"""Agents, threads, runs and approvals."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from agentic_api.deps import (
    Ctx,
    CurrentPrincipal,
    IdempotencyKey,
    Page,
    Runs,
    Uow,
    require_permission,
)
from agentic_api.errors import PROBLEM_RESPONSES
from agentic_api.sse import SSE_RESPONSE, run_event_stream, sse_response
from agentic_core.errors import NotFoundError
from agentic_db.repositories.base import PageResult
from agentic_schemas import api
from agentic_schemas.common import Page as PageOf
from agentic_schemas.enums import ApprovalStatus, RunMode
from agentic_services.prompts import PromptService
from agentic_services.runs.service import RunService

router = APIRouter(responses=PROBLEM_RESPONSES)

_LAST_EVENT_ID = Header(
    alias="Last-Event-ID",
    max_length=64,
    pattern=r"^\d+-\d+$",
    description="Resume after this event id (sent automatically by EventSource on reconnect).",
)


def page_of[S: BaseModel](result: PageResult[Any], schema: type[S]) -> PageOf[S]:
    return PageOf[S](
        items=[schema.model_validate(item) for item in result.items],
        next_cursor=result.next_cursor,
    )


# --------------------------------------------------------------------------- agents
@router.get(
    "/agents",
    response_model=list[api.AgentOut],
    tags=["agents"],
    dependencies=[Depends(require_permission("agents:read"))],
)
async def list_agents(uow: Uow) -> list[api.AgentOut]:
    return [api.AgentOut.model_validate(agent) for agent in await uow.agents.list()]


@router.get(
    "/tools",
    response_model=list[api.ToolOut],
    tags=["agents"],
    dependencies=[Depends(require_permission("agents:read"))],
)
async def list_tools(ctx: Ctx) -> list[api.ToolOut]:
    """Every registered tool (built in, agent defined and MCP) with its input schema."""
    return [
        api.ToolOut(
            name=tool.name,
            description=tool.description,
            requires_approval=tool.requires_approval,
            required_permission=tool.required_permission,
            input_schema=tool.input_schema,
        )
        for tool in ctx.tools.all()
    ]


@router.get(
    "/prompts/{name}/versions",
    response_model=list[api.PromptVersionOut],
    tags=["prompts"],
    dependencies=[Depends(require_permission("prompts:read"))],
)
async def list_prompt_versions(name: str, uow: Uow, ctx: Ctx) -> list[api.PromptVersionOut]:
    """Stored versions of a prompt, newest first. Version 0 is the default shipped in code."""
    service = PromptService(uow, ctx.agents)
    return [api.PromptVersionOut.model_validate(v) for v in await service.versions(name)]


@router.post(
    "/prompts/{name}/versions",
    response_model=api.PromptVersionOut,
    status_code=201,
    tags=["prompts"],
)
async def create_prompt_version(
    name: str,
    body: api.PromptVersionCreate,
    uow: Uow,
    ctx: Ctx,
    principal: Annotated[Any, Depends(require_permission("prompts:write"))],
) -> api.PromptVersionOut:
    version = await PromptService(uow, ctx.agents).create_version(
        name, body.template, principal, activate=body.activate
    )
    return api.PromptVersionOut.model_validate(version)


@router.post("/prompts/{name}/versions/{version}/activate", status_code=204, tags=["prompts"])
async def activate_prompt_version(
    name: str,
    version: int,
    uow: Uow,
    ctx: Ctx,
    principal: Annotated[Any, Depends(require_permission("prompts:write"))],
) -> None:
    """Make a version the one new runs use. Version 0 reverts to the code default."""
    await PromptService(uow, ctx.agents).activate(name, version, principal)


# --------------------------------------------------------------------------- threads
@router.get(
    "/threads",
    response_model=PageOf[api.ThreadOut],
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:read"))],
)
async def list_threads(runs: Runs, page: Page) -> PageOf[api.ThreadOut]:
    return page_of(await runs.list_threads(page), api.ThreadOut)


@router.post(
    "/threads",
    response_model=api.ThreadOut,
    status_code=201,
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:write"))],
)
async def create_thread(body: api.ThreadCreate, runs: Runs) -> api.ThreadOut:
    return api.ThreadOut.model_validate(await runs.create_thread(body.agent, body.title))


@router.get(
    "/threads/{thread_id}",
    response_model=api.ThreadOut,
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:read"))],
)
async def get_thread(thread_id: UUID, runs: Runs) -> api.ThreadOut:
    return api.ThreadOut.model_validate(await runs.get_thread(thread_id))


@router.patch(
    "/threads/{thread_id}",
    response_model=api.ThreadOut,
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:write"))],
)
async def update_thread(thread_id: UUID, body: api.ThreadUpdate, runs: Runs) -> api.ThreadOut:
    return api.ThreadOut.model_validate(await runs.rename_thread(thread_id, body.title))


@router.delete(
    "/threads/{thread_id}",
    status_code=204,
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:write"))],
)
async def delete_thread(thread_id: UUID, runs: Runs) -> None:
    await runs.delete_thread(thread_id)


@router.get(
    "/threads/{thread_id}/messages",
    response_model=list[api.MessageOut],
    tags=["threads"],
    dependencies=[Depends(require_permission("threads:read"))],
)
async def list_messages(thread_id: UUID, runs: Runs) -> list[api.MessageOut]:
    return [api.MessageOut.model_validate(m) for m in await runs.messages(thread_id)]


# --------------------------------------------------------------------------- runs
@router.get(
    "/threads/{thread_id}/runs",
    response_model=PageOf[api.RunOut],
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:read"))],
)
async def list_runs(thread_id: UUID, runs: Runs, page: Page) -> PageOf[api.RunOut]:
    return page_of(await runs.list_runs(thread_id, page), api.RunOut)


@router.post(
    "/threads/{thread_id}/runs",
    response_model=api.RunOut,
    status_code=202,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:create"))],
)
async def create_run(
    thread_id: UUID,
    body: api.RunCreate,
    runs: Runs,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> api.RunOut:
    """Add a user message to the thread and start a run.

    Returns immediately; follow progress on `GET /runs/{run_id}/events`.
    `mode=inline` executes in the API process, `mode=queued` on a worker.
    """
    run, created = await runs.create_run(thread_id, body, idempotency_key=idempotency_key)
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return api.RunOut.model_validate(run)


@router.post(
    "/threads/{thread_id}/runs/stream",
    response_class=StreamingResponse,
    responses=SSE_RESPONSE,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:create"))],
)
async def create_run_and_stream(
    thread_id: UUID,
    body: api.RunCreate,
    request: Request,
    ctx: Ctx,
    principal: CurrentPrincipal,
    idempotency_key: IdempotencyKey = None,
) -> StreamingResponse:
    """Start a run inline and stream its events on this same response.

    For API clients that want one round trip. Browsers should prefer
    `POST /runs` followed by `GET /runs/{run_id}/events`, which can reconnect.
    """
    inline = body.model_copy(update={"mode": RunMode.INLINE})
    # The run must be committed before streaming starts, so open the unit of
    # work here instead of using the request scoped dependency.
    async with ctx.database.unit_of_work(principal.tenant_id) as uow:
        run, _created = await RunService(ctx, uow, principal).create_run(
            thread_id, inline, idempotency_key=idempotency_key
        )
        run_id = run.id
    return sse_response(
        run_event_stream(
            ctx,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            last_event_id=None,
            is_disconnected=request.is_disconnected,
        )
    )


@router.get(
    "/runs/{run_id}",
    response_model=api.RunOut,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:read"))],
)
async def get_run(run_id: UUID, runs: Runs) -> api.RunOut:
    return api.RunOut.model_validate(await runs.get_run(run_id))


@router.get(
    "/runs/{run_id}/trace",
    response_model=api.RunTrace,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:read"))],
)
async def get_run_trace(run_id: UUID, runs: Runs) -> api.RunTrace:
    """Steps, tool calls and approvals of a run with tokens, latency and cost."""
    return await runs.trace(run_id)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=api.RunOut,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:create"))],
)
async def cancel_run(run_id: UUID, runs: Runs) -> api.RunOut:
    """Request cancellation. A running run stops at its next checkpoint."""
    return api.RunOut.model_validate(await runs.cancel_run(run_id))


@router.get(
    "/runs/{run_id}/events",
    response_class=StreamingResponse,
    responses=SSE_RESPONSE,
    tags=["runs"],
    dependencies=[Depends(require_permission("runs:read"))],
)
async def stream_run_events(
    run_id: UUID,
    request: Request,
    ctx: Ctx,
    principal: CurrentPrincipal,
    last_event_id: Annotated[str | None, _LAST_EVENT_ID] = None,
) -> StreamingResponse:
    """Stream typed run events. Reconnect with `Last-Event-ID` to resume without gaps."""
    # Authorise with a short lived unit of work; the stream itself holds no
    # database connection while it waits for events.
    async with ctx.database.unit_of_work(principal.tenant_id) as uow:
        try:
            await RunService(ctx, uow, principal).get_run(run_id)
        except NotFoundError:
            raise NotFoundError(f"run {run_id} was not found") from None
    return sse_response(
        run_event_stream(
            ctx,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            last_event_id=last_event_id,
            is_disconnected=request.is_disconnected,
        )
    )


# --------------------------------------------------------------------------- approvals
@router.get(
    "/approvals",
    response_model=PageOf[api.ApprovalOut],
    tags=["approvals"],
    dependencies=[Depends(require_permission("approvals:read"))],
)
async def list_approvals(
    runs: Runs,
    page: Page,
    status: Annotated[ApprovalStatus | None, Query(description="Filter by status")] = None,
) -> PageOf[api.ApprovalOut]:
    """The tenant's approvals inbox."""
    return page_of(await runs.list_approvals(page, status), api.ApprovalOut)


@router.post(
    "/approvals/{approval_id}/decision",
    response_model=api.ApprovalOut,
    tags=["approvals"],
    dependencies=[Depends(require_permission("approvals:decide"))],
)
async def decide_approval(
    approval_id: UUID, body: api.ApprovalDecision, runs: Runs
) -> api.ApprovalOut:
    """Approve or reject a pending tool call. The run resumes once nothing is pending."""
    approval = await runs.decide_approval(
        approval_id, approve=body.decision == "approve", reason=body.reason
    )
    return api.ApprovalOut.model_validate(approval)
