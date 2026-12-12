"""Rate limiting and bounded retries with exponential backoff."""

from __future__ import annotations

import time
from typing import Callable, TypeVar

from .base import TransientProviderError

T = TypeVar("T")


class RateLimiter:
    """Never call faster than min_interval seconds (per provider)."""

    def __init__(self, min_interval: float, monotonic=time.monotonic, sleep=time.sleep):
        self.min_interval = min_interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None and self.min_interval > 0:
            remaining = self.min_interval - (self._monotonic() - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._monotonic()


def with_retries(
    fn: Callable[[], T],
    attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    sleep=time.sleep,
    on_retry: Callable[[int, Exception], None] | None = None,
) -> T:
    """Retry only TransientProviderError, at most `attempts` times in total."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except TransientProviderError as exc:
            if attempt == attempts:
                raise
            if on_retry:
                on_retry(attempt, exc)
            sleep(min(max_delay, base_delay * 2 ** (attempt - 1)))
    raise AssertionError("unreachable")  # pragma: no cover
