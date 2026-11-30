"""
Unified process-wide rate limiter for Angel One SmartAPI REST endpoints.
Coordinates timing across AuthManager, StockMarketDataService, and strategy historical
candle calls so concurrent threads and back-to-back scans do not burst past SmartAPI limits.
"""

import threading
import time
from typing import Any


RATE_LIMIT_KEYWORDS = (
    "exceeding access rate",
    "too many requests",
    "ab1021",
    "429",
    "rate limit",
)


def is_smartapi_rate_limit_error(msg_or_err: Any) -> bool:
    """Returns True when a SmartAPI response message or exception indicates throttling."""
    text = str(msg_or_err or "").lower()
    if not text:
        return False
    return any(kw in text for kw in RATE_LIMIT_KEYWORDS)


class SmartApiRateLimiter:
    """Thread-safe coordinator enforcing global REST spacing and stricter candle spacing."""

    def __init__(self, rest_gap: float = 0.36, candle_gap: float = 1.65, candle_rest_gap: float = 0.55):
        self._lock = threading.Lock()
        self.rest_gap = rest_gap
        self.candle_gap = candle_gap
        self.candle_rest_gap = candle_rest_gap
        self._last_rest_ts: float = 0.0
        self._last_candle_ts: float = 0.0
        self._rest_cooldown_until: float = 0.0
        self._candle_cooldown_until: float = 0.0

    def wait_rest(self, min_gap: float | None = None) -> None:
        """Blocks until global SmartAPI REST spacing and any active backoff cooldown are satisfied."""
        gap = self.rest_gap if min_gap is None else max(0.0, float(min_gap))
        with self._lock:
            now = time.time()
            ready_at = max(self._last_rest_ts + gap, self._rest_cooldown_until)
            if ready_at > now:
                time.sleep(ready_at - now)
            self._last_rest_ts = time.time()

    def wait_candle(self, min_gap: float | None = None, rest_gap: float | None = None) -> None:
        """Blocks until both historical getCandleData spacing (>= 1.5s) and global REST spacing pass."""
        c_gap = self.candle_gap if min_gap is None else max(0.0, float(min_gap))
        r_gap = self.candle_rest_gap if rest_gap is None else max(0.0, float(rest_gap))
        with self._lock:
            now = time.time()
            ready_at = max(
                self._last_candle_ts + c_gap,
                self._last_rest_ts + r_gap,
                self._candle_cooldown_until,
                self._rest_cooldown_until,
            )
            if ready_at > now:
                time.sleep(ready_at - now)
            now_after = time.time()
            self._last_candle_ts = now_after
            self._last_rest_ts = now_after

    def trigger_rest_backoff(self, cooldown_seconds: float = 2.0) -> None:
        """Pushes back subsequent SmartAPI REST calls after a quote/market-data 429 error."""
        with self._lock:
            self._rest_cooldown_until = max(
                self._rest_cooldown_until,
                time.time() + max(0.0, float(cooldown_seconds)),
            )

    def trigger_candle_backoff(self, cooldown_seconds: float = 5.0) -> None:
        """Pushes back subsequent getCandleData retries and calls (4s-6s) after AB1021 / HTTP 429."""
        with self._lock:
            until = time.time() + max(0.0, float(cooldown_seconds))
            self._candle_cooldown_until = max(self._candle_cooldown_until, until)
            # Also yield a small rest gap so adjacent REST calls don't collide during recovery
            self._rest_cooldown_until = max(self._rest_cooldown_until, time.time() + 1.0)


SMARTAPI_RATE_LIMITER = SmartApiRateLimiter()

