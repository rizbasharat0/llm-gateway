# Code walkthrough

## Reading order

1. **`config/gateway.yaml`**: providers, prices, routes, circuit-breaker settings, teams.
   Everything the gateway does is driven from here.
2. **`gateway/config.py`**: how that file is validated at startup (`GatewayConfig.references_exist`)
   and how a price turns into integer micro-dollars (`Price.cost_micro_usd`).
3. **`gateway/main.py` → `chat_completions`**: the whole request path in one function:
   auth, route check, rate limit, budget reservation, routing, settlement, metrics, headers.
4. **`gateway/auth.py`**: API keys are hashed and compared in constant time.
5. **`gateway/ratelimit.py`**: the token-bucket Lua script and the two buckets per team.
6. **`gateway/budget.py`**: reserve/settle Lua scripts and the per-month Redis key.
7. **`gateway/router.py`**: the fallback loop, what counts as retryable, spans per attempt.
8. **`gateway/breaker.py`**: closed, open and half-open states.
9. **`gateway/providers/`**: `base.py` (the interface and error mapping), then the OpenAI,
   Anthropic, Ollama and mock adapters.
10. **`gateway/metrics.py`**: the Prometheus metrics and the OpenTelemetry setup.
11. **Tests**: `tests/test_breaker.py` and `tests/test_budget_and_limits.py` for the core
    mechanics, `tests/test_providers.py` for the adapters, `tests/test_gateway.py` for the
    HTTP behaviour end to end against a real Redis.

## Six decisions to be able to explain

### 1. Rate limits are token buckets in a Lua script
- **Where:** `gateway/ratelimit.py` → `TOKEN_BUCKET_LUA`, `RateLimiter.check`.
- **What:** each team has a requests bucket and a tokens bucket. The script refills the bucket
  for the time elapsed, takes the cost if it fits, and returns how long to wait if not.
- **Why:** one round trip, and atomic: with several gateway replicas, two requests can't both
  read "1 token left" and both proceed. Token buckets allow short bursts but hold the average.
- **Proof:** `test_token_bucket_allows_a_burst_then_refills_over_time`.

### 2. Budgets are reserved before the call and settled after
- **Where:** `gateway/budget.py` → `RESERVE_LUA`, `SETTLE_LUA`; used in `main.chat_completions`.
- **What:** reserve the worst case (estimated input + `max_tokens`, on the most expensive target
  in the route, because a fallback might land there). After the call, release the reservation
  and add the real cost. On failure, release it and charge nothing.
- **Why:** checking "spent < budget" before the call lets 50 concurrent requests all pass and
  overspend. Reserving inside one atomic script can't.
- **Proof:** `test_concurrent_reservations_never_exceed_the_budget` (50 racers, exactly 6 fit).

### 3. Only transient failures fall back
- **Where:** `gateway/providers/base.py` → `raise_for_status`, `post_json`; `gateway/router.py`.
- **What:** timeouts, connection errors, 429 and 5xx are `retryable`; other 4xx are not.
- **Why:** a malformed request fails on every provider. Retrying it wastes time and money and
  hides the real error from the caller.
- **Proof:** `test_a_bad_request_is_not_retried_elsewhere`, `test_falls_back_on_timeout_and_rate_limit`.

### 4. A circuit breaker per target
- **Where:** `gateway/breaker.py` → `CircuitBreaker.allow`, `record_failure`, `record_success`.
- **What:** 3 consecutive failures open the circuit for 30 s; then one trial call decides.
- **Why:** without it, every request pays the full timeout of a dead provider before falling back.
- **Proof:** `test_circuit_breaker_stops_calling_a_failing_provider` and `tests/test_breaker.py`.

### 5. Provider adapters normalise everything to one shape
- **Where:** `gateway/providers/*.py` → `complete`; `gateway/schemas.py` → `Completion`.
- **What:** Anthropic takes the system prompt as a separate field and names its stop reasons
  differently; Ollama reports token counts as `prompt_eval_count` / `eval_count`. Each adapter
  hides that and returns content, input tokens, output tokens and a finish reason.
- **Why:** the router, budget and metrics code never branch on the provider.

### 6. Money is integer micro-dollars
- **Where:** `gateway/config.py` → `Price.cost_micro_usd`.
- **What:** prices are `Decimal` per 1M tokens, so `tokens × price` is exactly micro-dollars;
  it is rounded up and stored as an integer in Redis (`HINCRBY`).
- **Why:** float sums drift, and rounding up means a team is never under-charged.
- **Proof:** `test_cost_is_integer_micro_dollars_rounded_up`.
