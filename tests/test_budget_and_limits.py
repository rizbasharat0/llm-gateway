import asyncio

from gateway.budget import BudgetLedger, month_key
from gateway.ratelimit import RateLimiter


async def test_concurrent_reservations_never_exceed_the_budget(redis):
    ledger = BudgetLedger(redis)
    # 50 requests race for a 1,000 micro-USD budget, 150 each: exactly 6 fit.
    results = await asyncio.gather(*(ledger.reserve("t", 1_000, 150) for _ in range(50)))
    assert sum(results) == 6
    spent, reserved = await ledger.usage("t")
    assert (spent, reserved) == (0, 900)


async def test_settle_swaps_the_reservation_for_the_actual_cost(redis):
    ledger = BudgetLedger(redis)
    assert await ledger.reserve("t", 1_000, 400)
    await ledger.settle("t", reserved_micro=400, actual_micro=37)
    assert await ledger.usage("t") == (37, 0)
    await ledger.reserve("t", 1_000, 100)
    await ledger.release("t", 100)
    assert await ledger.usage("t") == (37, 0)


async def test_budget_keys_are_per_calendar_month():
    from datetime import UTC, datetime

    assert month_key("t", datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == "budget:t:2026-12"
    assert month_key("t", datetime(2027, 1, 1, 0, 0, tzinfo=UTC)) == "budget:t:2027-01"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


async def test_token_bucket_allows_a_burst_then_refills_over_time(redis):
    clock = Clock()
    limiter = RateLimiter(redis, clock=clock)
    # 60 requests/minute = 1 per second, bucket holds 60.
    for _ in range(60):
        assert (await limiter.check("t", 60, 10_000, 1))[0]
    ok, which, wait = await limiter.check("t", 60, 10_000, 1)
    assert (ok, which) == (False, "requests")
    assert 0.9 <= wait <= 1.0
    clock.now += 1.0
    assert (await limiter.check("t", 60, 10_000, 1))[0]


async def test_token_limit_counts_tokens_not_requests(redis):
    clock = Clock()
    limiter = RateLimiter(redis, clock=clock)
    assert (await limiter.check("t", 100, 1_000, 600))[0]
    ok, which, wait = await limiter.check("t", 100, 1_000, 600)
    assert (ok, which) == (False, "tokens")
    assert wait > 0
    # Larger than the whole bucket: can never succeed, so no retry time is offered.
    assert await limiter.check("t", 100, 1_000, 5_000) == (False, "tokens", None)
