"""OpenTelemetry spans and metrics following the GenAI semantic conventions.

Every model call (``chat``/``embeddings``) and every tool execution
(``execute_tool``) is a span, nested under an ``invoke_agent`` span per run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

_TRACER_NAME = "agentic_runtime"
_token_usage = metrics.get_meter(_TRACER_NAME).create_histogram(
    "gen_ai.client.token.usage", unit="{token}", description="Tokens used per model call"
)
_operation_duration = metrics.get_meter(_TRACER_NAME).create_histogram(
    "gen_ai.client.operation.duration", unit="s", description="Duration of GenAI operations"
)


@contextmanager
def genai_span(
    operation: str,
    target: str,
    *,
    kind: SpanKind = SpanKind.CLIENT,
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """Start a ``{operation} {target}`` span and record failures on it."""
    tracer = trace.get_tracer(_TRACER_NAME)
    with tracer.start_as_current_span(f"{operation} {target}".strip(), kind=kind) as span:
        span.set_attribute("gen_ai.operation.name", operation)
        for key, value in (attributes or {}).items():
            if value is not None:
                span.set_attribute(key, value)
        try:
            yield span
        except BaseException as exc:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
            raise


def record_model_call(
    span: Span,
    *,
    operation: str,
    provider: str,
    request_model: str,
    response_model: str,
    input_tokens: int,
    output_tokens: int,
    finish_reason: str | None,
    duration_seconds: float,
) -> None:
    span.set_attribute("gen_ai.response.model", response_model)
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    if finish_reason:
        span.set_attribute("gen_ai.response.finish_reasons", [finish_reason])
    common = {
        "gen_ai.operation.name": operation,
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": request_model,
    }
    _token_usage.record(input_tokens, {**common, "gen_ai.token.type": "input"})
    _token_usage.record(output_tokens, {**common, "gen_ai.token.type": "output"})
    _operation_duration.record(duration_seconds, common)
