"""Server Sent Events for run progress.

Wire format per event::

    id: <stream position>        resume point, sent back as Last-Event-ID
    event: <event type>          e.g. message.delta
    data: <RunEvent as JSON>

The stream stays open across approval pauses and closes after a terminal event
(``run.completed``, ``run.failed``, ``run.cancelled``). Clients reconnect with
``Last-Event-ID`` and continue exactly where they stopped.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi.responses import StreamingResponse

from agentic_schemas.enums import RunStatus
from agentic_schemas.events import (
    TERMINAL_EVENT_TYPES,
    RunCancelled,
    RunCompleted,
    RunEvent,
    RunFailed,
    UsageTotals,
)
from agentic_services.context import AppContext
from agentic_services.runs.events import START, StoredEvent

KEEPALIVE = ": keep-alive\n\n"
RETRY_HINT = "retry: 2000\n\n"
_BLOCK_MS = 15_000

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",  # tell nginx not to buffer the stream
    "Connection": "keep-alive",
}


def format_event(event: StoredEvent) -> str:
    return f"id: {event.id}\nevent: {event.type}\ndata: {event.data}\n\n"


async def _final_event(ctx: AppContext, tenant_id: UUID, run_id: UUID) -> RunEvent | None:
    """The terminal event of a finished run, rebuilt from the database."""
    async with ctx.database.unit_of_work(tenant_id) as uow:
        run = await uow.runs.get(run_id)
        if run is None or not run.status.is_terminal:
            return None
        if run.status == RunStatus.COMPLETED:
            return RunCompleted(
                run_id=run.id, output=run.output, usage=UsageTotals.model_validate(run.usage)
            )
        if run.status == RunStatus.CANCELLED:
            return RunCancelled(run_id=run.id)
        return RunFailed(
            run_id=run.id,
            error_code=run.error_code or "internal_error",
            message=run.error_message or "The run failed.",
        )


async def run_event_stream(
    ctx: AppContext,
    *,
    tenant_id: UUID,
    run_id: UUID,
    last_event_id: str | None,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    position = last_event_id or START
    yield RETRY_HINT
    block_ms = 0  # first read returns immediately so replays are instant
    while not await is_disconnected():
        events = await ctx.events.read(run_id, position, block_ms=block_ms)
        block_ms = _BLOCK_MS
        if not events:
            # Nothing new. If the run is already over (and its stream has been
            # fully delivered or has expired) end with a synthesised final event.
            final = await _final_event(ctx, tenant_id, run_id)
            if final is not None:
                yield f"event: {final.type}\ndata: {final.model_dump_json()}\n\n"
                return
            yield KEEPALIVE
            continue
        for event in events:
            position = event.id
            yield format_event(event)
            if event.type in TERMINAL_EVENT_TYPES:
                return


def sse_response(stream: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


#: OpenAPI declaration for SSE routes; the schema reference gives clients typed events.
SSE_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "Server Sent Events. Each `data:` line is one RunEvent as JSON.",
        "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/RunEvent"}}},
    }
}
