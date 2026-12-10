"""Process-local circuit breaker for the semantic cache path."""

import time
from collections.abc import Callable
from typing import Literal

from app.core.config import Settings


class SemanticGuard:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self.clock = clock
        self.state: Literal["closed", "open", "half_open"] = "closed"
        self.epoch = 0
        self.failures = 0
        self.first_failure = 0.0
        self.initial_cooldown = (
            min(settings.cache_semantic_guard_cooldown_ms, settings.cache_semantic_guard_max_ms)
            / 1000
        )
        self.cooldown = self.initial_cooldown
        self.reopen_at = 0.0
        self.probes = 0
        self.successes = 0
        self.started_at = self.clock()
        self.opened_at = self.started_at
        self.open_seconds = 0.0

    def open_fraction(self) -> float:
        now = self.clock()
        elapsed = now - self.started_at
        opened = self.open_seconds
        if self.state == "open":
            opened += now - self.opened_at
        return min(1.0, opened / elapsed) if elapsed > 0 else 0.0

    def acquire(self) -> int | None:
        if self.state == "open":
            if self.clock() < self.reopen_at:
                return None
            self.open_seconds += self.clock() - self.opened_at
            self.state = "half_open"
        if self.state == "half_open":
            if self.probes >= self.settings.cache_semantic_guard_probes:
                return None
            self.probes += 1
        return self.epoch

    def record(self, ticket: int, successful: bool | None) -> None:
        if ticket != self.epoch:
            return
        if successful is None:
            if self.state == "half_open":
                self.probes -= 1
            return
        if self.state == "half_open":
            if successful:
                self.probes -= 1
                self.successes += 1
                if self.successes == self.settings.cache_semantic_guard_probes:
                    self.state = "closed"
                    self.failures = 0
                    self.cooldown = self.initial_cooldown
                    self.epoch += 1
            else:
                self._open()
            return
        if successful:
            self.failures = 0
            return
        now = self.clock()
        if not self.failures or now - self.first_failure >= (
            self.settings.cache_semantic_guard_window_ms / 1000
        ):
            self.first_failure = now
            self.failures = 0
        self.failures += 1
        if self.failures >= self.settings.cache_semantic_guard_failures:
            self._open()

    def _open(self) -> None:
        self.opened_at = self.clock()
        self.state = "open"
        self.epoch += 1
        self.reopen_at = self.clock() + self.cooldown
        self.cooldown = min(
            self.cooldown * self.settings.cache_semantic_guard_backoff_factor,
            self.settings.cache_semantic_guard_max_ms / 1000,
        )
        self.probes = self.successes = 0
