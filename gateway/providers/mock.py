"""A provider that needs no API key: answers deterministically, with optional latency and failures.

It keeps the demo and the tests runnable offline, and `fail_next` lets tests
force failures to exercise fallback and the circuit breaker.
"""

from __future__ import annotations

import asyncio
import random

from ..config import ProviderConfig
from ..schemas import ChatRequest, Completion
from ..tokens import estimate_tokens
from .base import ProviderError


class MockProvider:
    name = "mock"

    def __init__(self, cfg: ProviderConfig, rng: random.Random | None = None, name: str = "mock"):
        self.name = name
        self._cfg = cfg
        self._rng = rng or random.Random()
        self._forced_failures = 0
        self.calls = 0

    def enabled(self) -> bool:
        return True

    def fail_next(self, count: int) -> None:
        self._forced_failures = count

    async def complete(self, model: str, request: ChatRequest, max_tokens: int) -> Completion:
        self.calls += 1
        if self._cfg.latency_ms:
            await asyncio.sleep(self._cfg.latency_ms / 1000 * (0.5 + self._rng.random()))
        if self._forced_failures > 0:
            self._forced_failures -= 1
            raise ProviderError("mock forced failure", retryable=True, status=503)
        if self._rng.random() < self._cfg.failure_rate:
            raise ProviderError("mock simulated outage", retryable=True, status=503)

        last = next((m.content for m in reversed(request.messages) if m.role == "user"), "")
        words = f"[{self.name}:{model}] You said: {last}".split()
        content = " ".join(words[: max(1, max_tokens)])
        return Completion(
            content=content,
            input_tokens=estimate_tokens(request.messages),
            output_tokens=len(content) // 4 + 1,
            finish_reason="length" if len(words) > max_tokens else "stop",
        )
