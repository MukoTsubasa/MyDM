"""Thread-safe token-bucket rate limiter (global + per-job caps)."""

from __future__ import annotations

import threading
import time

MAX_BURST = 8 * 1024 * 1024  # don't allow more than 8 MB of instantaneous burst
MIN_CAPACITY = 256 * 1024  # at least one full download read, even at low rates


class TokenBucket:
    """A classic token bucket. ``rate <= 0`` means unlimited."""

    def __init__(self, rate: float = 0.0):
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.rate = 0.0
        self.capacity = 1.0
        self.tokens = 1.0
        self.last = time.monotonic()
        self.set_rate(rate)

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self.rate = max(0.0, float(rate or 0))
            self.capacity = min(MAX_BURST, max(float(MIN_CAPACITY), self.rate))
            self.tokens = min(self.tokens, self.capacity)
            self.last = time.monotonic()

    def acquire(self, amount: int, stop: threading.Event | None = None) -> bool:
        if amount <= 0:
            return True
        while True:
            if stop is not None and stop.is_set():
                return False
            with self._lock:
                if self.rate <= 0:
                    return True
                current = time.monotonic()
                self.tokens = min(
                    self.capacity,
                    self.tokens + (current - self.last) * self.rate,
                )
                self.last = current
                if self.tokens >= amount:
                    self.tokens -= amount
                    return True
                wait = (amount - self.tokens) / self.rate
            # Interruptible wait (XDM SpeedLimiter style): pause wakes it at once.
            self._wake.wait(min(wait, 0.05))
            self._wake.clear()

    def wake(self) -> None:
        self._wake.set()


class RateLimiter:
    """Shared limiter: honours both the per-job cap and the global cap."""

    def __init__(self, global_rate: float = 0.0):
        self.global_bucket = TokenBucket(global_rate)
        self._job_buckets: dict[str, TokenBucket] = {}
        self._lock = threading.RLock()

    def set_global(self, rate: float) -> None:
        self.global_bucket.set_rate(rate)

    def set_job(self, job_id: str, rate: float) -> None:
        with self._lock:
            bucket = self._job_buckets.get(job_id)
            if bucket is None:
                bucket = TokenBucket(rate)
                self._job_buckets[job_id] = bucket
            else:
                bucket.set_rate(rate)

    def remove_job(self, job_id: str) -> None:
        with self._lock:
            self._job_buckets.pop(job_id, None)

    def wake(self, job_id: str | None = None) -> None:
        self.global_bucket.wake()
        if job_id:
            with self._lock:
                bucket = self._job_buckets.get(job_id)
            if bucket:
                bucket.wake()

    def acquire(self, job_id: str, amount: int,
                stop: threading.Event | None = None) -> bool:
        with self._lock:
            bucket = self._job_buckets.get(job_id)
        if bucket is not None:
            if not bucket.acquire(amount, stop):
                return False
        return self.global_bucket.acquire(amount, stop)
