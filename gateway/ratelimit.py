"""Per-team token buckets in Redis, updated atomically by a Lua script."""

from __future__ import annotations

import time
from dataclasses import dataclass

from redis.asyncio import Redis

# KEYS[1] bucket key; ARGV: capacity, refill per ms, cost, now (ms).
# Refills the bucket for the time elapsed, then takes `cost` if there is enough.
# Returns {allowed (0/1), tokens left, ms until `cost` would be available}.
TOKEN_BUCKET_LUA = """
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local now = tonumber(ARGV[4])

local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now

tokens = math.min(capacity, tokens + math.max(0, now - ts) * refill_per_ms)

local allowed = 0
local wait_ms = 0
if cost <= tokens then
  tokens = tokens - cost
  allowed = 1
else
  wait_ms = math.ceil((cost - tokens) / refill_per_ms)
end

redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', KEYS[1], math.ceil(capacity / refill_per_ms) + 1000)
return {allowed, math.floor(tokens), wait_ms}
"""


@dataclass
class LimitResult:
    allowed: bool
    remaining: int
    retry_after_s: float


class RateLimiter:
    """Two buckets per team: requests per minute and tokens per minute."""

    def __init__(self, redis: Redis, clock=time.time):
        self._redis = redis
        self._script = redis.register_script(TOKEN_BUCKET_LUA)
        self._clock = clock

    async def _take(self, key: str, per_minute: int, cost: int) -> LimitResult:
        now_ms = int(self._clock() * 1000)
        allowed, remaining, wait_ms = await self._script(
            keys=[key], args=[per_minute, per_minute / 60_000, cost, now_ms]
        )
        return LimitResult(bool(allowed), int(remaining), int(wait_ms) / 1000)

    async def check(self, team: str, requests_per_minute: int, tokens_per_minute: int, tokens: int):
        """Returns (ok, which limit was hit, seconds to wait)."""
        if tokens > tokens_per_minute:
            # Could never fit in the bucket, even when it is full.
            return False, "tokens", None
        req = await self._take(f"rl:{team}:requests", requests_per_minute, 1)
        if not req.allowed:
            return False, "requests", req.retry_after_s
        tok = await self._take(f"rl:{team}:tokens", tokens_per_minute, tokens)
        if not tok.allowed:
            return False, "tokens", tok.retry_after_s
        return True, None, 0.0
