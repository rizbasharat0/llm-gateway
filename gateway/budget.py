"""Monthly spend per team, in integer micro-dollars, with reserve-then-settle.

Before a call the gateway reserves the worst-case cost (estimated input +
max_tokens output on the most expensive target in the route). After the call
it releases the reservation and adds the real cost. Concurrent requests
therefore can't overshoot the budget by more than one call's rounding.
"""

from __future__ import annotations

from datetime import UTC, datetime

from redis.asyncio import Redis

RESERVE_LUA = """
local limit = tonumber(ARGV[1])
local amount = tonumber(ARGV[2])
local spent = tonumber(redis.call('HGET', KEYS[1], 'spent') or '0')
local reserved = tonumber(redis.call('HGET', KEYS[1], 'reserved') or '0')
if spent + reserved + amount > limit then
  return {0, spent, reserved}
end
redis.call('HINCRBY', KEYS[1], 'reserved', amount)
redis.call('EXPIRE', KEYS[1], 3456000)  -- 40 days, the key is per calendar month
return {1, spent, reserved + amount}
"""

SETTLE_LUA = """
redis.call('HINCRBY', KEYS[1], 'reserved', -tonumber(ARGV[1]))
return redis.call('HINCRBY', KEYS[1], 'spent', tonumber(ARGV[2]))
"""


def month_key(team: str, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return f"budget:{team}:{now:%Y-%m}"


class BudgetLedger:
    def __init__(self, redis: Redis):
        self._redis = redis
        self._reserve = redis.register_script(RESERVE_LUA)
        self._settle = redis.register_script(SETTLE_LUA)

    async def reserve(self, team: str, limit_micro: int, amount_micro: int) -> bool:
        ok, _, _ = await self._reserve(keys=[month_key(team)], args=[limit_micro, amount_micro])
        return bool(ok)

    async def settle(self, team: str, reserved_micro: int, actual_micro: int) -> None:
        await self._settle(keys=[month_key(team)], args=[reserved_micro, actual_micro])

    async def release(self, team: str, reserved_micro: int) -> None:
        await self.settle(team, reserved_micro, 0)

    async def usage(self, team: str) -> tuple[int, int]:
        spent, reserved = await self._redis.hmget(month_key(team), "spent", "reserved")
        return int(spent or 0), int(reserved or 0)
