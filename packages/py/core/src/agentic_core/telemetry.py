"""OpenTelemetry setup shared by every service.

Tracing and metrics are always created (so instrumented code never branches),
but spans are only exported when ``OTEL_ENABLED=true`` and an OTLP endpoint is
configured. Any OTLP/HTTP backend works: a collector, Tempo, Jaeger, Langfuse.
"""

from __future__ import annotations

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from agentic_core.settings import Settings

_state: dict[str, TracerProvider | MeterProvider] = {}


def setup_telemetry(
    settings: Settings,
    *,
    service: str,
    span_processors: list[SpanProcessor] | None = None,
    metric_readers: list[MetricReader] | None = None,
) -> TracerProvider:
    """Install global tracer and meter providers. Idempotent per process.

    ``span_processors`` / ``metric_readers`` let tests attach in memory exporters.
    """
    existing = _state.get("tracer")
    if isinstance(existing, TracerProvider):
        for processor in span_processors or []:
            existing.add_span_processor(processor)
        return existing

    resource = Resource.create(
        {
            "service.name": f"{settings.app_name}-{service}",
            "service.namespace": settings.app_name,
            "deployment.environment.name": settings.environment,
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    readers: list[MetricReader] = list(metric_readers or [])
    export = settings.otel_enabled and bool(settings.otel_exporter_otlp_endpoint)
    if export:
        base = settings.otel_exporter_otlp_endpoint.rstrip("/")
        headers = settings.otlp_headers()
        tracer_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers))
        )
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=f"{base}/v1/metrics", headers=headers)
            )
        )
    for processor in span_processors or []:
        tracer_provider.add_span_processor(processor)
    meter_provider = MeterProvider(resource=resource, metric_readers=readers)

    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(meter_provider)
    HTTPXClientInstrumentor().instrument(tracer_provider=tracer_provider)
    _state["tracer"] = tracer_provider
    _state["meter"] = meter_provider
    return tracer_provider


def shutdown_telemetry() -> None:
    """Flush and stop exporters. Safe to call when telemetry was never set up."""
    tracer = _state.pop("tracer", None)
    meter = _state.pop("meter", None)
    if isinstance(tracer, TracerProvider):
        tracer.shutdown()
    if isinstance(meter, MeterProvider):
        meter.shutdown()


def get_tracer(name: str) -> trace.Tracer:
    return trace.get_tracer(name)


def get_meter(name: str) -> metrics.Meter:
    return metrics.get_meter(name)
