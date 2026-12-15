from gateway.breaker import CircuitBreaker


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_opens_after_consecutive_failures_and_skips_during_cooldown():
    clock = Clock()
    cb = CircuitBreaker(threshold=3, cooldown_s=30, clock=clock)
    for _ in range(2):
        cb.record_failure("p/m")
    assert cb.allow("p/m")
    cb.record_failure("p/m")
    assert cb.status("p/m") == "open"
    assert not cb.allow("p/m")
    clock.now = 29.9
    assert not cb.allow("p/m")


def test_success_resets_the_failure_count():
    cb = CircuitBreaker(threshold=3, cooldown_s=30, clock=Clock())
    cb.record_failure("p/m")
    cb.record_failure("p/m")
    cb.record_success("p/m")
    cb.record_failure("p/m")
    cb.record_failure("p/m")
    assert cb.status("p/m") == "closed"


def test_half_open_lets_exactly_one_trial_through():
    clock = Clock()
    cb = CircuitBreaker(threshold=1, cooldown_s=10, clock=clock)
    cb.record_failure("p/m")
    clock.now = 10
    assert cb.status("p/m") == "half_open"
    assert cb.allow("p/m")
    assert not cb.allow("p/m")  # second caller waits for the trial's result


def test_failed_trial_reopens_and_successful_trial_closes():
    clock = Clock()
    cb = CircuitBreaker(threshold=1, cooldown_s=10, clock=clock)
    cb.record_failure("p/m")
    clock.now = 10
    cb.allow("p/m")
    cb.record_failure("p/m")
    assert cb.status("p/m") == "open"
    clock.now = 20
    cb.allow("p/m")
    cb.record_success("p/m")
    assert cb.status("p/m") == "closed"


def test_targets_are_independent():
    cb = CircuitBreaker(threshold=1, cooldown_s=10, clock=Clock())
    cb.record_failure("a/x")
    assert not cb.allow("a/x")
    assert cb.allow("b/y")
