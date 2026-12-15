"""Fallback routing: try each target of a route in order until one answers."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from opentelemetry import trace

from . import metrics
from .breaker import CircuitBreaker
from .providers.base import Provider, ProviderError
from .schemas import ChatRequest, Completion

tracer = trace.get_tracer("llm-gateway")


@dataclass
class Attempt:
    target: str
    outcome: str  # ok | error | skipped_disabled | skipped_open_circuit
    detail: str = ""
    latency_ms: int = 0


@dataclass
class RouteResult:
    target: str
    completion: Completion
    attempts: list[Attempt] = field(default_factory=list)


class AllTargetsFailed(Exception):
    def __init__(self, attempts: list[Attempt]):
        super().__init__("all targets failed")
        self.attempts = attempts


class NonRetryableError(Exception):
    """The request itself was rejected (e.g. 400). Another provider would reject it too."""

    def __init__(self, attempt: Attempt, status: int | None):
        super().__init__(attempt.detail)
        self.attempt = attempt
        self.status = status


class Router:
    def __init__(self, providers: dict[str, Provider], breaker: CircuitBreaker):
        self._providers = providers
        self._breaker = breaker

    async def complete(
        self, route: str, targets: list[str], request: ChatRequest, max_tokens: int
    ) -> RouteResult:
        attempts: list[Attempt] = []
        for target in targets:
            provider_name, model = target.split("/", 1)
            provider = self._providers[provider_name]

            if not provider.enabled():
                attempts.append(Attempt(target, "skipped_disabled", "no credentials configured"))
                continue
            if not self._breaker.allow(target):
                attempts.append(Attempt(target, "skipped_open_circuit", "circuit open"))
                metrics.PROVIDER_ATTEMPTS.labels(provider_name, model, "skipped_open_circuit").inc()
                continue

            started = time.perf_counter()
            with tracer.start_as_current_span("provider.call") as span:
                span.set_attributes({"gateway.target": target, "gateway.route": route})
                try:
                    completion = await provider.complete(model, request, max_tokens)
                except ProviderError as e:
                    elapsed = int((time.perf_counter() - started) * 1000)
                    span.set_attribute("gateway.error", str(e))
                    span.set_status(trace.StatusCode.ERROR)
                    metrics.PROVIDER_LATENCY.labels(provider_name).observe(elapsed / 1000)
                    attempt = Attempt(target, "error", str(e), elapsed)
                    if not e.retryable:
                        # The provider is up (it answered); the request itself was bad.
                        self._breaker.record_success(target)
                        metrics.PROVIDER_ATTEMPTS.labels(provider_name, model, "rejected").inc()
                        raise NonRetryableError(attempt, e.status) from e
                    self._breaker.record_failure(target)
                    metrics.PROVIDER_ATTEMPTS.labels(provider_name, model, "error").inc()
                    attempts.append(attempt)
                    continue

            elapsed = int((time.perf_counter() - started) * 1000)
            self._breaker.record_success(target)
            metrics.PROVIDER_ATTEMPTS.labels(provider_name, model, "ok").inc()
            metrics.PROVIDER_LATENCY.labels(provider_name).observe(elapsed / 1000)
            attempts.append(Attempt(target, "ok", latency_ms=elapsed))
            if any(a.outcome == "error" for a in attempts):
                metrics.FALLBACKS.labels(route).inc()
            return RouteResult(target, completion, attempts)

        raise AllTargetsFailed(attempts)
