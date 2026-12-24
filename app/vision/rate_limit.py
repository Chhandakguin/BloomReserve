"""Thread-safe per-workspace sliding-window rate limiter for public demo AI endpoints."""

from __future__ import annotations

from collections import deque
import math
import threading
import time
from typing import Callable
import uuid

from app.vision.errors import VisionRateLimitExceededError


class SlidingWindowRateLimiter:
    """Bounded per-workspace sliding-window request limiter."""

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[uuid.UUID, deque[float]] = {}

    def check_and_record(
        self,
        workspace_id: uuid.UUID,
        *,
        max_requests: int,
        error_factory: Callable[[str, int], Exception] | None = None,
        limit_label: str = "Vision inspection",
    ) -> None:
        """Record a request for `workspace_id` or raise on rate-limit exhaustion."""
        now = self._clock()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._buckets.get(workspace_id)
            if bucket is None:
                bucket = deque()
                self._buckets[workspace_id] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = max(
                    1, math.ceil((bucket[0] + self._window_seconds) - now)
                )
                msg = f"{limit_label} rate limit exceeded ({max_requests} requests per minute)."
                if error_factory is not None:
                    raise error_factory(msg, retry_after)
                raise VisionRateLimitExceededError(
                    msg,
                    retry_after_seconds=retry_after,
                )
            bucket.append(now)

    def reset(self) -> None:
        """Clear all recorded workspace windows (for isolated testing)."""
        with self._lock:
            self._buckets.clear()
