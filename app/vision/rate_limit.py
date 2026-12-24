"""Thread-safe per-workspace and shared aggregate sliding-window rate limiter for AI endpoints."""

from __future__ import annotations

from collections import deque
import math
import threading
import time
from typing import Callable
import uuid

from app.vision.errors import VisionRateLimitExceededError


class SlidingWindowRateLimiter:
    """Bounded per-workspace + shared aggregate sliding-window request limiter."""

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
        self._global_bucket: deque[float] = deque()

    def _prune_stale_workspaces(self, cutoff: float) -> None:
        stale_keys = [
            ws_id
            for ws_id, q in self._buckets.items()
            if not q or q[-1] <= cutoff
        ]
        for ws_id in stale_keys:
            del self._buckets[ws_id]

    def check_and_record(
        self,
        workspace_id: uuid.UUID,
        *,
        max_requests: int,
        global_max_requests: int | None = None,
        error_factory: Callable[[str, int], Exception] | None = None,
        limit_label: str = "Vision inspection",
    ) -> None:
        """Atomically enforce per-workspace and optional aggregate limits, then record."""
        now = self._clock()
        cutoff = now - self._window_seconds
        with self._lock:
            while self._global_bucket and self._global_bucket[0] <= cutoff:
                self._global_bucket.popleft()

            bucket = self._buckets.get(workspace_id)
            if bucket is not None:
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if not bucket:
                    del self._buckets[workspace_id]
                    bucket = None

            if bucket is not None and len(bucket) >= max_requests:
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

            if (
                global_max_requests is not None
                and len(self._global_bucket) >= global_max_requests
            ):
                retry_after = max(
                    1, math.ceil((self._global_bucket[0] + self._window_seconds) - now)
                )
                msg = (
                    f"{limit_label} shared provider rate limit exceeded "
                    f"({global_max_requests} requests per minute)."
                )
                if error_factory is not None:
                    raise error_factory(msg, retry_after)
                raise VisionRateLimitExceededError(
                    msg,
                    retry_after_seconds=retry_after,
                )

            if len(self._buckets) > 1024:
                self._prune_stale_workspaces(cutoff)

            if bucket is None:
                bucket = deque()
                self._buckets[workspace_id] = bucket
            bucket.append(now)
            self._global_bucket.append(now)

    def reset(self) -> None:
        """Clear all recorded workspace and aggregate windows (for isolated testing)."""
        with self._lock:
            self._buckets.clear()
            self._global_bucket.clear()
