"""OpenTelemetry spans for database statements.

Implemented with SQLAlchemy engine events so it works with any SQLAlchemy 2.x
release (the contrib instrumentation lags behind new minor versions).
Statements are recorded as sent to the driver, with bind placeholders, so no
parameter values (and therefore no personal data) end up in traces.
"""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

_SPAN_KEY = "_agentic_otel_span"
_MAX_STATEMENT_CHARS = 2000


def instrument_engine(engine: AsyncEngine) -> None:
    sync_engine = engine.sync_engine
    database = sync_engine.url.database or ""
    tracer = trace.get_tracer("agentic_db")

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _start(
        _conn: Any, _cursor: Any, statement: str, _params: Any, context: Any, _many: bool
    ) -> None:
        operation = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else "QUERY"
        span = tracer.start_span(
            f"{operation} {database}".strip(),
            kind=SpanKind.CLIENT,
            attributes={
                "db.system.name": "postgresql",
                "db.namespace": database,
                "db.operation.name": operation,
                "db.query.text": statement[:_MAX_STATEMENT_CHARS],
            },
        )
        if context is not None:
            setattr(context, _SPAN_KEY, span)

    @event.listens_for(sync_engine, "after_cursor_execute")
    def _end(
        _conn: Any, _cursor: Any, _statement: str, _params: Any, context: Any, _many: bool
    ) -> None:
        span = getattr(context, _SPAN_KEY, None)
        if span is not None:
            span.end()

    @event.listens_for(sync_engine, "handle_error")
    def _error(exception_context: Any) -> None:
        span = getattr(exception_context.execution_context, _SPAN_KEY, None)
        if span is not None:
            error = exception_context.original_exception
            span.set_attribute("error.type", type(error).__name__)
            span.set_status(Status(StatusCode.ERROR))
            span.end()
