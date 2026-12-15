"""Send a burst of mixed traffic through the gateway so the dashboards have something to show.

Usage: python scripts/demo_traffic.py [--url http://localhost:8000] [--requests 200]
Works with no provider API keys: the `demo` route uses the built-in mock providers.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import random

import httpx

# Demo keys from config/gateway.yaml (only their SHA-256 hashes are stored there).
TEAMS = {
    "search": "gk_demo_search_7f3a9c",
    "support": "gk_demo_support_2b8e41",
    "tiny": "gk_demo_tiny_5d0c77",
}
PROMPTS = [
    "Summarise this support ticket in one line.",
    "Translate 'good morning' to Urdu.",
    "Write a haiku about rate limits.",
    "What is a circuit breaker in distributed systems?",
]


async def one(client: httpx.AsyncClient, stats: collections.Counter, targets: collections.Counter) -> None:
    team = random.choices(list(TEAMS), weights=[6, 3, 1])[0]
    route = random.choice(["demo", "demo", "chat-fast"])
    r = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEAMS[team]}"},
        json={
            "model": route,
            "messages": [{"role": "user", "content": random.choice(PROMPTS)}],
            "max_tokens": 64,
        },
    )
    stats[f"{team} {r.status_code}"] += 1
    if r.status_code == 200:
        targets[r.headers["X-Gateway-Target"]] += 1


async def main(url: str, total: int, concurrency: int) -> None:
    stats: collections.Counter = collections.Counter()
    targets: collections.Counter = collections.Counter()
    sem = asyncio.Semaphore(concurrency)

    async def guarded(client):
        async with sem:
            await one(client, stats, targets)

    async with httpx.AsyncClient(base_url=url, timeout=30) as client:
        await asyncio.gather(*(guarded(client) for _ in range(total)))
        usage = {}
        for team, key in TEAMS.items():
            r = await client.get("/v1/usage", headers={"Authorization": f"Bearer {key}"})
            usage[team] = r.json()

    print("Responses by team and status:")
    for key, n in sorted(stats.items()):
        print(f"  {key}: {n}")
    print("Answered by:")
    for key, n in targets.most_common():
        print(f"  {key}: {n}")
    print("Spend this month:")
    for team, u in usage.items():
        print(f"  {team}: ${u['spent_usd']:.6f} of ${u['month_budget_usd']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()
    asyncio.run(main(args.url, args.requests, args.concurrency))
