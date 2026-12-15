"""Prometheus metrics (scraped from /metrics) and OpenTelemetry tracing setup."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

REQUESTS = Counter("gateway_requests_total", "Chat requests by outcome", ["team", "route", "status"])
REQUEST_LATENCY = Histogram(
    "gateway_request_duration_seconds",
    "End-to-end latency of chat requests",
    ["route"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
)
PROVIDER_ATTEMPTS = Counter(
    "gateway_provider_attempts_total",
    "Calls to each provider/model by outcome",
    ["provider", "model", "outcome"],
)
PROVIDER_LATENCY = Histogram(
    "gateway_provider_latency_seconds",
    "Latency of individual provider calls",
    ["provider"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
)
FALLBACKS = Counter("gateway_fallbacks_total", "Requests answered by a fallback target", ["route"])
TOKENS = Counter("gateway_tokens_total", "Tokens used", ["team", "provider", "direction"])
COST = Counter("gateway_cost_usd_total", "Spend in USD", ["team"])
REJECTIONS = Counter(
    "gateway_rejections_total", "Requests refused before any provider call", ["team", "reason"]
)


def setup_tracing(service_name: str, otlp_endpoint: str | None) -> None:
    """Export spans over OTLP/HTTP when an endpoint is configured; otherwise tracing is a no-op."""
    if not otlp_endpoint:
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{otlp_endpoint}/v1/traces")))
    trace.set_tracer_provider(provider)
