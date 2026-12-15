"""Per-target circuit breaker: skip a target that keeps failing, then probe it again later.

closed    -> calls go through; consecutive failures are counted
open      -> after `threshold` consecutive failures; calls are skipped for `cooldown_s`
half-open -> after the cooldown one trial call is let through; success closes, failure re-opens

State is per gateway process. Several replicas each learn about a dead provider
on their own, which is acceptable: it costs a few failed calls, not correctness.
"""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None
    trial_in_flight: bool = False


class CircuitBreaker:
    def __init__(self, threshold: int, cooldown_s: float, clock=time.monotonic):
        self._threshold = threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._states: dict[str, _State] = {}

    def _state(self, target: str) -> _State:
        return self._states.setdefault(target, _State())

    def status(self, target: str) -> str:
        s = self._state(target)
        if s.opened_at is None:
            return "closed"
        if self._clock() - s.opened_at >= self._cooldown:
            return "half_open"
        return "open"

    def allow(self, target: str) -> bool:
        s = self._state(target)
        state = self.status(target)
        if state == "closed":
            return True
        if state == "half_open" and not s.trial_in_flight:
            s.trial_in_flight = True
            return True
        return False

    def record_success(self, target: str) -> None:
        self._states[target] = _State()

    def record_failure(self, target: str) -> None:
        s = self._state(target)
        s.trial_in_flight = False
        s.failures += 1
        if s.failures >= self._threshold or s.opened_at is not None:
            s.opened_at = self._clock()  # open, or re-open after a failed trial
