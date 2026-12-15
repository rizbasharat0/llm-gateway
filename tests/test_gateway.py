import httpx
import respx

from gateway.budget import month_key

from .conftest import ALPHA, LIMITED, chat

OPENAI = "https://openai.test/v1/chat/completions"
ANTHROPIC = "https://anthropic.test/v1/messages"
OPENAI_OK = {
    "choices": [{"message": {"content": "from openai"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
}
ANTHROPIC_OK = {
    "content": [{"type": "text", "text": "from anthropic"}],
    "usage": {"input_tokens": 10, "output_tokens": 5},
    "stop_reason": "end_turn",
}


# --- auth and route access -------------------------------------------------------


async def test_requires_a_valid_api_key(gateway):
    r = await gateway.post("/v1/chat/completions", json=chat())
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"
    r = await gateway.post("/v1/chat/completions", json=chat(), headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


async def test_unknown_route_is_404_and_other_teams_routes_are_403(gateway):
    assert (await gateway.post("/v1/chat/completions", json=chat("gpt-99"), headers=ALPHA)).status_code == 404
    r = await gateway.post("/v1/chat/completions", json=chat("secret"), headers=ALPHA)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "route_not_allowed"


# --- routing and fallback -----------------------------------------------------------


async def test_skips_providers_without_credentials_and_answers_from_the_mock(gateway):
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "mock/echo"
    assert "You said: Hello there" in body["choices"][0]["message"]["content"]
    assert r.headers["X-Gateway-Attempts"] == (
        "openai/gpt-4o-mini=skipped_disabled, anthropic/claude-haiku-5-5=skipped_disabled, mock/echo=ok"
    )


@respx.mock
async def test_falls_back_to_the_next_provider_on_5xx(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    monkeypatch.setenv("TEST_ANTHROPIC_KEY", "ak")
    respx.post(OPENAI).respond(503)
    respx.post(ANTHROPIC).respond(200, json=ANTHROPIC_OK)
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 200
    assert r.headers["X-Gateway-Target"] == "anthropic/claude-haiku-5-5"
    assert r.headers["X-Gateway-Attempts"].startswith(
        "openai/gpt-4o-mini=error, anthropic/claude-haiku-5-5=ok"
    )
    assert r.json()["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


@respx.mock
async def test_falls_back_on_timeout_and_rate_limit(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    monkeypatch.setenv("TEST_ANTHROPIC_KEY", "ak")
    respx.post(OPENAI).mock(side_effect=httpx.ConnectTimeout("down"))
    respx.post(ANTHROPIC).respond(429)
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 200
    assert r.headers["X-Gateway-Target"] == "mock/echo"


@respx.mock
async def test_a_bad_request_is_not_retried_elsewhere(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    monkeypatch.setenv("TEST_ANTHROPIC_KEY", "ak")
    respx.post(OPENAI).respond(400, json={"error": "bad"})
    anthropic = respx.post(ANTHROPIC).respond(200, json=ANTHROPIC_OK)
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "provider_rejected_request"
    assert anthropic.call_count == 0
    assert await gateway.components.budget.usage("alpha") == (0, 0)  # reservation released


@respx.mock
async def test_502_when_every_target_fails_and_nothing_is_charged(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    respx.post(OPENAI).respond(500)
    gateway.components.providers["mock"].fail_next(1)
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 502
    message = r.json()["error"]["message"]
    assert "openai/gpt-4o-mini: error" in message and "mock/echo: error" in message
    assert await gateway.components.budget.usage("alpha") == (0, 0)


@respx.mock
async def test_circuit_breaker_stops_calling_a_failing_provider(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    openai = respx.post(OPENAI).respond(503)
    for _ in range(3):
        assert (await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)).status_code == 200
    assert openai.call_count == 3
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    assert r.status_code == 200
    assert openai.call_count == 3  # skipped while the circuit is open
    assert "openai/gpt-4o-mini=skipped_open_circuit" in r.headers["X-Gateway-Attempts"]
    routes = (await gateway.get("/v1/routes", headers=ALPHA)).json()
    assert routes["chat-fast"][0] == {"target": "openai/gpt-4o-mini", "enabled": True, "circuit": "open"}


async def test_a_second_mock_provider_can_be_configured_by_type(gateway):
    r = await gateway.post("/v1/chat/completions", json=chat("demo"), headers=ALPHA)
    assert r.status_code == 200
    assert r.headers["X-Gateway-Attempts"].startswith("flaky/echo=error, mock/echo=ok")


# --- money ---------------------------------------------------------------------------


@respx.mock
async def test_charges_the_actual_cost_of_the_provider_that_answered(gateway, monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk")
    respx.post(OPENAI).respond(200, json=OPENAI_OK)
    r = await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    # gpt-4o-mini: 10 * 0.15 + 5 * 0.60 = 4.5 micro-USD, rounded up to 5
    assert r.headers["X-Gateway-Cost-USD"] == "0.000005"
    usage = (await gateway.get("/v1/usage", headers=ALPHA)).json()
    assert usage["spent_usd"] == 0.000005
    assert usage["reserved_usd"] == 0


async def test_402_once_the_monthly_budget_is_used(gateway, redis):
    # limited team: $0.002 budget. Pretend most of it is already spent.
    await redis.hset(month_key("limited"), mapping={"spent": 1_990, "reserved": 0})
    r = await gateway.post("/v1/chat/completions", json=chat("mock-only"), headers=LIMITED)
    assert r.status_code == 402
    assert r.json()["error"]["code"] == "budget_exhausted"


# --- rate limits ---------------------------------------------------------------------


async def test_429_with_retry_after_when_requests_per_minute_is_exceeded(gateway):
    for _ in range(3):  # limited team: 3 requests/minute
        assert (
            await gateway.post("/v1/chat/completions", json=chat("mock-only"), headers=LIMITED)
        ).status_code == 200
    r = await gateway.post("/v1/chat/completions", json=chat("mock-only"), headers=LIMITED)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(r.headers["Retry-After"]) <= 21


async def test_413_when_one_request_can_never_fit_the_token_limit(gateway):
    r = await gateway.post("/v1/chat/completions", json=chat("mock-only", max_tokens=5000), headers=LIMITED)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "request_too_large"


async def test_validation_errors_are_400_class(gateway):
    r = await gateway.post("/v1/chat/completions", json={"model": "chat-fast", "messages": []}, headers=ALPHA)
    assert r.status_code == 422


# --- operations ----------------------------------------------------------------------


async def test_health_and_metrics(gateway):
    assert (await gateway.get("/healthz")).json() == {"status": "ok", "redis": "up"}
    await gateway.post("/v1/chat/completions", json=chat(), headers=ALPHA)
    text = (await gateway.get("/metrics")).text
    assert 'gateway_requests_total{route="chat-fast",status="ok",team="alpha"}' in text
    assert "gateway_provider_latency_seconds_bucket" in text
