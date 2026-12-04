"""进程内滑动窗口限流。

单进程内存实现，够用且零依赖；多副本部署时应替换为 Redis 令牌桶。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque


class RateLimiter:
    def __init__(self, per_minute: int, window_seconds: float = 60.0) -> None:
        self.limit = max(1, per_minute)
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str) -> tuple[bool, float]:
        """返回 (是否放行, 建议重试秒数)。"""
        now = time.monotonic()
        async with self._lock:
            bucket = self._hits.setdefault(key, deque())
            cutoff = now - self.window
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(0.0, self.window - (now - bucket[0]))
                return False, round(retry_after, 1)
            bucket.append(now)
            if len(self._hits) > 10_000:
                self._prune(now)
            return True, 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        for key in [k for k, bucket in self._hits.items() if not bucket or bucket[-1] < cutoff]:
            self._hits.pop(key, None)
