"""限流：进程内滑动窗口 + Redis 固定窗口，两种后端可切换。

单副本默认用内存，零依赖；多副本部署时配置 REDIS_URL，计数在副本间共享。
Redis 不可用时不拖垮主链路：记录一次告警并自动降级到进程内计数。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import Settings

logger = logging.getLogger(__name__)

# INCR + 仅首次设置过期，保证"计数"和"过期"不会拆成两条命令被并发插队
_FIXED_WINDOW_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


class RateLimiter(Protocol):
    async def hit(self, key: str) -> tuple[bool, float]:
        """返回 (是否放行, 建议重试秒数)。"""
        ...

    async def aclose(self) -> None: ...


class InMemoryRateLimiter:
    """滑动窗口：保留窗口内的每次命中时间，超过 limit 就拒绝。"""

    backend = "memory"

    def __init__(self, per_minute: int, window_seconds: float = 60.0) -> None:
        self.limit = max(1, per_minute)
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str) -> tuple[bool, float]:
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

    async def aclose(self) -> None:  # pragma: no cover - 无需释放资源
        return None


class RedisRateLimiter:
    """固定窗口：key 里带窗口编号，Redis 侧原子自增。

    固定窗口的边界效应是"两个窗口交界处最多 2 倍放行"，对聊天接口足够；
    要更平滑可以换令牌桶，属于后续增强。
    """

    backend = "redis"

    def __init__(self, client: Redis, per_minute: int, window_seconds: float = 60.0) -> None:
        self.client = client
        self.limit = max(1, per_minute)
        self.window = window_seconds
        self._fallback = InMemoryRateLimiter(per_minute, window_seconds)
        self._degraded = False

    async def hit(self, key: str) -> tuple[bool, float]:
        window_id = int(time.time() // self.window)
        redis_key = f"ratelimit:{key}:{window_id}"
        try:
            count = int(await self.client.eval(_FIXED_WINDOW_LUA, 1, redis_key, int(self.window) + 1))
        except (RedisError, OSError) as exc:
            if not self._degraded:
                logger.warning("Redis 限流不可用，降级为进程内限流：%s", exc)
                self._degraded = True
            return await self._fallback.hit(key)
        if count > self.limit:
            retry_after = await self._ttl(redis_key)
            return False, retry_after
        return True, 0.0

    async def _ttl(self, key: str) -> float:
        try:
            ttl = int(await self.client.ttl(key))
        except (RedisError, OSError):
            ttl = int(self.window)
        return float(ttl if ttl > 0 else self.window)

    async def aclose(self) -> None:
        await self.client.aclose()


def build_rate_limiter(settings: Settings) -> RateLimiter:
    """按配置选择后端；Redis 连接失败留到首次请求再降级，避免启动即挂。"""
    if not settings.use_redis_limiter:
        return InMemoryRateLimiter(settings.rate_limit_per_minute)
    client = Redis.from_url(
        settings.redis_url,
        socket_timeout=settings.redis_timeout_seconds,
        socket_connect_timeout=settings.redis_timeout_seconds,
        decode_responses=True,
    )
    logger.info("限流后端：redis（%s）", settings.redis_url)
    return RedisRateLimiter(client, settings.rate_limit_per_minute)
