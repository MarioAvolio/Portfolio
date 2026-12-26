"""Per-subject token bucket for authenticated routes."""

import math
import time
from collections.abc import Callable

MAX_SUBJECTS = 10_000


class RateLimiter:
    """``per_minute`` requests per subject, refilled continuously."""

    # ponytail: in memory, so one gateway replica; move to a shared store to scale out

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._capacity, self._clock = per_minute, clock
        self._buckets: dict[str, tuple[float, float]] = {}

    def retry_after(self, subject: str) -> int:
        """Takes one request; returns 0, or the seconds to wait when none is left."""
        now = self._clock()
        rate = self._capacity / 60
        tokens, seen = self._buckets.pop(subject, (float(self._capacity), now))
        tokens = min(self._capacity, tokens + (now - seen) * rate)
        wait = 0 if tokens >= 1 else math.ceil((1 - tokens) / rate)
        self._buckets[subject] = (tokens - 1 if not wait else tokens, now)
        if len(self._buckets) > MAX_SUBJECTS:
            del self._buckets[next(iter(self._buckets))]  # least recently seen
        return wait
