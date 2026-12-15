# llm-gateway

A proxy that every LLM request in a company goes through. Teams call one
OpenAI-compatible endpoint; the gateway picks a provider, falls back to the next
one when a provider is slow or down, enforces each team's rate limits and monthly
budget, and records metrics and traces for every call.

> **Portfolio project.** It runs end to end with no API keys: built-in mock
> providers stand in for OpenAI and Anthropic. Add real keys and the same routes
> call the real providers. Model prices in `config/gateway.yaml` are example
> values; check current provider pricing before trusting the cost numbers.

**Stack:** Python 3.12, FastAPI, httpx, Redis (Lua scripts), Prometheus, Grafana,
OpenTelemetry + Jaeger, pytest, Docker, GitHub Actions.

## What it does

- **One API for every provider.** `POST /v1/chat/completions` in OpenAI's format. Existing
  OpenAI SDKs work by changing `base_url` and the key.
- **Fallback routing.** A route such as `chat-fast` is an ordered list:
  `openai/gpt-4o-mini → anthropic/claude-haiku-5-5 → ollama/llama3.2 → mock/echo`.
  Timeouts, 429s, 5xx and connection errors move on to the next target. A 400 does
  not: if the request is bad, another provider would reject it too.
- **Circuit breaker.** After 3 consecutive failures a target is skipped for 30 seconds,
  then a single trial request decides whether it is back.
- **Per-team rate limits.** Requests per minute and tokens per minute, as token
  buckets in Redis updated by one atomic Lua script. Over the limit: `429` with `Retry-After`.
- **Per-team monthly budgets.** Before a call the gateway *reserves* the worst-case cost;
  after it, it swaps the reservation for the real cost. Concurrent requests can't
  overspend, and failed calls cost nothing. Out of budget: `402`.
- **Observability.** Prometheus metrics (requests, latency, provider outcomes, fallbacks,
  tokens, spend, refusals), a provisioned Grafana dashboard, and OpenTelemetry traces
  with a span per provider attempt.
- **Response headers that explain the routing:**
  `X-Gateway-Target`, `X-Gateway-Attempts` (e.g. `flaky/echo=error, mock/echo=ok`),
  `X-Gateway-Cost-USD`.

## Architecture

```mermaid
flowchart LR
    client[Team service / OpenAI SDK] -->|Bearer team key| gw

    subgraph gw[Gateway: FastAPI]
        auth[Auth: SHA-256 key lookup] --> limits[Rate limits: token buckets]
        limits --> budget[Budget: reserve worst case]
        budget --> router[Router: ordered targets + circuit breaker]
        router --> settle[Settle real cost, record metrics]
    end

    limits <--> redis[(Redis)]
    budget <--> redis
    router --> openai[OpenAI]
    router --> anthropic[Anthropic]
    router --> ollama[Ollama]
    router --> mock[Mock providers]
    gw -->|/metrics| prom[Prometheus] --> grafana[Grafana]
    gw -->|OTLP traces| jaeger[Jaeger]
```

## Request lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant P1 as Provider 1
    participant P2 as Provider 2
    C->>G: POST /v1/chat/completions (model = route)
    G->>G: authenticate team, check route is allowed
    G->>R: token buckets: requests + estimated tokens
    alt over the limit
        G-->>C: 429 Retry-After
    end
    G->>R: reserve worst-case cost
    alt budget used up
        G-->>C: 402
    end
    G->>P1: call (circuit closed)
    P1-->>G: 503
    G->>P2: fallback
    P2-->>G: 200 + token usage
    G->>R: release reservation, add real cost
    G-->>C: 200 + X-Gateway-* headers
```

## Run it

```bash
docker compose up --build          # gateway, Redis, Prometheus, Grafana, Jaeger
python scripts/demo_traffic.py     # 200 mixed requests from 3 teams
```

- API and Swagger UI: http://localhost:8000/docs
- Grafana dashboard: http://localhost:3000 (opens on "LLM Gateway")
- Jaeger traces: http://localhost:16686 (service `llm-gateway`)

Without Docker (Python 3.12+ and a local Redis):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
uvicorn gateway.main:app --reload
pytest -q
```

To use real providers, set any of `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OLLAMA_BASE_URL`
(see `.env.example`). A provider without credentials is skipped, never called.

### Demo keys

The config stores only SHA-256 hashes. These plaintext keys are for local demos:

| Team | Key | Budget / month | Limits | Routes |
|---|---|---|---|---|
| search | `gk_demo_search_7f3a9c` | $50 | 120 req/min, 60k tokens/min | chat-fast, chat-smart, demo |
| support | `gk_demo_support_2b8e41` | $10 | 30 req/min, 20k tokens/min | chat-fast, local-only, demo |
| tiny | `gk_demo_tiny_5d0c77` | $0.01 | 5 req/min, 2k tokens/min | chat-fast, demo |

```bash
curl -i localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer gk_demo_search_7f3a9c' -H 'content-type: application/json' \
  -d '{"model": "demo", "messages": [{"role": "user", "content": "Hello"}]}'
```

The `demo` route sends traffic to `flaky`, a mock that fails 35% of the time, then falls
back to `mock`. It shows fallbacks and the circuit breaker opening without any API keys.

With the OpenAI Python SDK:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="gk_demo_search_7f3a9c")
client.chat.completions.create(model="chat-fast", messages=[{"role": "user", "content": "Hi"}])
```

## API

| Method | Path | What it does |
|---|---|---|
| POST | `/v1/chat/completions` | OpenAI-format chat completion; `model` is a route name |
| GET | `/v1/usage` | The team's spend, reservations and remaining budget this month |
| GET | `/v1/routes` | The team's routes, each target's enabled flag and circuit state |
| GET | `/healthz` | `200` when Redis answers |
| GET | `/metrics` | Prometheus metrics |

Errors use OpenAI's shape, `{"error": {"message", "type", "code"}}`:
`401` bad key · `403` route not allowed for the team · `404` unknown route ·
`413` a request too large for the team's token limit · `429` rate limited ·
`402` budget used up · `400` the provider rejected the request · `502` every target failed.

## Design decisions

1. **Atomic limits in Redis, not in the app.** Both the token bucket and the budget
   reservation are single Lua scripts, so several gateway replicas share limits without
   races. A test fires 50 concurrent reservations at a budget that fits exactly 6.
2. **Reserve, then settle.** The exact cost is only known after the call, so the gateway
   holds the worst case (estimated input + `max_tokens` on the priciest target in the route)
   and corrects it afterwards. Same idea as a card authorization hold.
3. **Integer micro-dollars.** Prices are `Decimal`; costs are rounded *up* to whole
   micro-dollars and stored as integers. No float drift in spend totals.
4. **Retryable vs. not.** Only transient failures (timeouts, 429, 5xx, connection errors)
   trigger fallback and count against the circuit breaker. A 400 goes straight back to
   the caller, and the reservation is released.
5. **Providers are adapters behind one interface.** OpenAI, Anthropic (system prompt moved to
   its own field, stop reasons mapped) and Ollama each translate to one `Completion` shape.
   Adding a provider is one class and one config entry.
6. **Config validated at startup.** A route that points at a model without a price, or a team
   that references a missing route, stops the gateway from booting instead of failing at 2 am.

A guided tour of the code: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## Known limitations

- No streaming responses yet (`stream: true`); requests are answered in one piece.
- Circuit-breaker state is per process. Each replica learns about an outage on its own,
  which costs a few failed calls, not correctness.
- Token counts before the call are estimated (about 4 characters per token). Spend uses
  the provider's real usage numbers afterwards.
- If the gateway crashes mid-call, that call's reservation is not released until the
  month's key expires. A production version would store reservations with their own TTL.
- Team keys live in the config file; a real deployment would keep them in a database
  with rotation.

## License

[MIT](LICENSE) © 2026 Rizwan Basharat Ali
