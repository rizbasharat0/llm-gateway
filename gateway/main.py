"""The FastAPI app: one OpenAI-compatible endpoint plus usage, health and metrics."""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis

from . import metrics
from .auth import TeamDirectory
from .breaker import CircuitBreaker
from .budget import BudgetLedger
from .config import GatewayConfig, Settings, Team, load_config
from .providers.anthropic import AnthropicProvider
from .providers.base import Provider
from .providers.mock import MockProvider
from .providers.ollama import OllamaProvider
from .providers.openai import OpenAIProvider
from .ratelimit import RateLimiter
from .router import AllTargetsFailed, NonRetryableError, Router
from .schemas import ChatRequest
from .tokens import estimate_tokens

tracer = trace.get_tracer("llm-gateway")


class GatewayError(Exception):
    """Rendered as an OpenAI-style error body: {"error": {"message", "type", "code"}}."""

    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


@dataclass
class Components:
    config: GatewayConfig
    settings: Settings
    redis: Redis
    http: httpx.AsyncClient
    teams: TeamDirectory
    limiter: RateLimiter
    budget: BudgetLedger
    providers: dict[str, Provider]
    breaker: CircuitBreaker
    router: Router


def build_components(
    settings: Settings, config: GatewayConfig, redis: Redis, http: httpx.AsyncClient
) -> Components:
    providers: dict[str, Provider] = {}
    for name, cfg in config.providers.items():
        kind = cfg.type or name
        if kind == "openai":
            providers[name] = OpenAIProvider(cfg, http, name)
        elif kind == "anthropic":
            providers[name] = AnthropicProvider(cfg, http, name)
        elif kind == "ollama":
            providers[name] = OllamaProvider(cfg, http, name)
        else:
            providers[name] = MockProvider(cfg, name=name)
    breaker = CircuitBreaker(config.circuit_breaker.failure_threshold, config.circuit_breaker.cooldown_s)
    return Components(
        config=config,
        settings=settings,
        redis=redis,
        http=http,
        teams=TeamDirectory(config.teams),
        limiter=RateLimiter(redis),
        budget=BudgetLedger(redis),
        providers=providers,
        breaker=breaker,
        router=Router(providers, breaker),
    )


def create_app(settings: Settings | None = None, components: Components | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if components is not None:
            app.state.c = components
            yield
            return
        metrics.setup_tracing(settings.service_name, settings.otel_exporter_otlp_endpoint)
        redis = Redis.from_url(settings.redis_url, decode_responses=True)
        async with httpx.AsyncClient() as http:
            app.state.c = build_components(settings, load_config(settings.config_path), redis, http)
            yield
        await redis.aclose()

    app = FastAPI(
        title="LLM Gateway",
        version="1.0.0",
        description="OpenAI-compatible gateway with fallback routing, per-team budgets and rate limits.",
        lifespan=lifespan,
    )

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, e: GatewayError):
        return JSONResponse(
            {"error": {"message": e.message, "type": "gateway_error", "code": e.code}},
            status_code=e.status,
            headers=e.headers,
        )

    def c(request: Request) -> Components:
        return request.app.state.c

    def current_team(request: Request, authorization: str | None = Header(default=None)) -> Team:
        team = c(request).teams.authenticate(authorization)
        if team is None:
            raise GatewayError(
                401, "invalid_api_key", "Missing or invalid API key (Authorization: Bearer ...)"
            )
        return team

    @app.post("/v1/chat/completions")
    async def chat_completions(body: ChatRequest, request: Request, team: Team = Depends(current_team)):
        comp = c(request)
        started = time.perf_counter()
        route = body.model

        with tracer.start_as_current_span("gateway.request") as span:
            span.set_attributes({"gateway.team": team.name, "gateway.route": route})

            if route not in comp.config.routes:
                raise GatewayError(404, "unknown_model", f"Unknown model/route {route!r}")
            if route not in team.routes:
                metrics.REJECTIONS.labels(team.name, "route_not_allowed").inc()
                raise GatewayError(403, "route_not_allowed", f"Team {team.name!r} may not use {route!r}")

            targets = comp.config.routes[route]
            max_tokens = body.max_tokens or comp.settings.default_max_tokens
            est_input = estimate_tokens(body.messages)

            ok, which, retry_after = await comp.limiter.check(
                team.name, team.requests_per_minute, team.tokens_per_minute, est_input + max_tokens
            )
            if not ok:
                metrics.REJECTIONS.labels(team.name, f"rate_limit_{which}").inc()
                if retry_after is None:
                    raise GatewayError(
                        413,
                        "request_too_large",
                        f"This request needs about {est_input + max_tokens} tokens, more than the "
                        f"team's {team.tokens_per_minute} tokens per minute. "
                        "Lower max_tokens or shorten the prompt.",
                    )
                raise GatewayError(
                    429,
                    "rate_limited",
                    f"Rate limit reached ({which} per minute). Retry after {retry_after:.1f}s.",
                    {"Retry-After": str(max(1, round(retry_after + 0.5)))},
                )

            # Reserve the worst case across the route, so a fallback can't overspend.
            reserve = max(comp.config.models[t].cost_micro_usd(est_input, max_tokens) for t in targets)
            if not await comp.budget.reserve(team.name, team.monthly_budget_micro_usd, reserve):
                metrics.REJECTIONS.labels(team.name, "budget_exhausted").inc()
                raise GatewayError(
                    402,
                    "budget_exhausted",
                    f"Team {team.name!r} has used its monthly budget of "
                    f"${team.monthly_budget_usd}. It resets on the 1st (UTC).",
                )

            try:
                result = await comp.router.complete(route, targets, body, max_tokens)
            except NonRetryableError as e:
                await comp.budget.release(team.name, reserve)
                metrics.REQUESTS.labels(team.name, route, "rejected_by_provider").inc()
                raise GatewayError(
                    e.status if e.status and 400 <= e.status < 500 else 400,
                    "provider_rejected_request",
                    f"{e.attempt.target} rejected the request: {e.attempt.detail}",
                ) from e
            except AllTargetsFailed as e:
                await comp.budget.release(team.name, reserve)
                metrics.REQUESTS.labels(team.name, route, "all_failed").inc()
                tried = "; ".join(f"{a.target}: {a.outcome} {a.detail}".strip() for a in e.attempts)
                raise GatewayError(502, "all_providers_failed", f"No provider could answer. {tried}") from e

            completion = result.completion
            cost = comp.config.models[result.target].cost_micro_usd(
                completion.input_tokens, completion.output_tokens
            )
            await comp.budget.settle(team.name, reserve, cost)

            provider = result.target.split("/", 1)[0]
            metrics.REQUESTS.labels(team.name, route, "ok").inc()
            metrics.TOKENS.labels(team.name, provider, "input").inc(completion.input_tokens)
            metrics.TOKENS.labels(team.name, provider, "output").inc(completion.output_tokens)
            metrics.COST.labels(team.name).inc(cost / 1_000_000)
            metrics.REQUEST_LATENCY.labels(route).observe(time.perf_counter() - started)
            span.set_attributes({"gateway.target": result.target, "gateway.attempts": len(result.attempts)})

        response = JSONResponse(
            {
                "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": result.target,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": completion.content},
                        "finish_reason": completion.finish_reason,
                    }
                ],
                "usage": {
                    "prompt_tokens": completion.input_tokens,
                    "completion_tokens": completion.output_tokens,
                    "total_tokens": completion.input_tokens + completion.output_tokens,
                },
            }
        )
        response.headers["X-Gateway-Route"] = route
        response.headers["X-Gateway-Target"] = result.target
        response.headers["X-Gateway-Attempts"] = ", ".join(f"{a.target}={a.outcome}" for a in result.attempts)
        response.headers["X-Gateway-Cost-USD"] = f"{cost / 1_000_000:.6f}"
        return response

    @app.get("/v1/usage")
    async def usage(request: Request, team: Team = Depends(current_team)):
        spent, reserved = await c(request).budget.usage(team.name)
        limit = team.monthly_budget_micro_usd
        return {
            "team": team.name,
            "month_budget_usd": float(team.monthly_budget_usd),
            "spent_usd": spent / 1_000_000,
            "reserved_usd": reserved / 1_000_000,
            "remaining_usd": max(0, limit - spent - reserved) / 1_000_000,
            "routes": team.routes,
        }

    @app.get("/v1/routes")
    async def routes(request: Request, team: Team = Depends(current_team)):
        comp = c(request)
        return {
            name: [
                {
                    "target": t,
                    "enabled": comp.providers[t.split("/", 1)[0]].enabled(),
                    "circuit": comp.breaker.status(t),
                }
                for t in comp.config.routes[name]
            ]
            for name in team.routes
        }

    @app.get("/healthz")
    async def healthz(request: Request):
        try:
            await c(request).redis.ping()
        except Exception:
            return JSONResponse({"status": "degraded", "redis": "down"}, status_code=503)
        return {"status": "ok", "redis": "up"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
