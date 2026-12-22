"""Fixed-window counters, the model APIM's rate-limit and quota policies use: a counter per
(subscription, window) that resets when the window rolls over. Clock is injectable for tests."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class FixedWindow:
    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._counts: dict[tuple[str, int, int], int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, period_s: int) -> tuple[bool, int, int]:
        """Count one call. Returns (allowed, remaining, seconds until the window resets).
        A rejected call is not counted, like APIM (a client hammering a 429 doesn't extend it)."""
        now = self._clock()
        window = int(now // period_s)
        retry_after = max(1, int((window + 1) * period_s - now))
        with self._lock:
            k = (key, period_s, window)
            used = self._counts.get(k, 0)
            if used >= limit:
                return False, 0, retry_after
            self._counts[k] = used + 1
            if len(self._counts) > 10_000:  # drop expired windows
                self._counts = {kk: v for kk, v in self._counts.items()
                                if kk[2] >= int(now // kk[1])}
            return True, limit - used - 1, retry_after
