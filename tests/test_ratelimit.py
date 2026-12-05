"""限流后端选择与行为测试（不依赖真实 Redis）。"""

from __future__ import annotations

import pytest
from redis.exceptions import RedisError

from app.config import Settings
from app.services.ratelimit import (
    InMemoryRateLimiter,
    RedisRateLimiter,
    build_rate_limiter,
)


class _StubRedis:
    """最小 Redis 替身：只实现 eval/ttl/aclose，便于验证固定窗口逻辑。"""

    def __init__(self, fail: bool = False) -> None:
        self.counts: dict[str, int] = {}
        self.fail = fail
        self.closed = False

    async def eval(self, _script: str, _numkeys: int, key: str, _ttl: int) -> int:
        if self.fail:
            raise RedisError("connection refused")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def ttl(self, _key: str) -> int:
        return 42

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def frozen_time(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    clock = {"now": 1_000.0}

    def _monotonic() -> float:
        return clock["now"]

    monkeypatch.setattr("app.services.ratelimit.time.monotonic", _monotonic)
    return clock


async def test_memory_limiter_allows_within_window_and_blocks_after(frozen_time: dict[str, float]) -> None:
    limiter = InMemoryRateLimiter(per_minute=2, window_seconds=60)
    assert await limiter.hit("user:1") == (True, 0.0)
    assert await limiter.hit("user:1") == (True, 0.0)
    allowed, retry_after = await limiter.hit("user:1")
    assert allowed is False
    assert retry_after > 0

    # 窗口滑过去之后重新放行
    frozen_time["now"] += 61
    assert await limiter.hit("user:1") == (True, 0.0)


async def test_memory_limiter_isolated_per_key(frozen_time: dict[str, float]) -> None:
    limiter = InMemoryRateLimiter(per_minute=1, window_seconds=60)
    assert (await limiter.hit("a"))[0] is True
    assert (await limiter.hit("b"))[0] is True
    assert (await limiter.hit("a"))[0] is False


async def test_redis_limiter_fixed_window_counts() -> None:
    client = _StubRedis()
    limiter = RedisRateLimiter(client, per_minute=2, window_seconds=60)  # type: ignore[arg-type]
    assert (await limiter.hit("u1"))[0] is True
    assert (await limiter.hit("u1"))[0] is True
    allowed, retry_after = await limiter.hit("u1")
    assert allowed is False
    assert retry_after == 42.0
    await limiter.aclose()
    assert client.closed is True


async def test_redis_limiter_falls_back_when_redis_down() -> None:
    limiter = RedisRateLimiter(_StubRedis(fail=True), per_minute=1, window_seconds=60)  # type: ignore[arg-type]
    assert (await limiter.hit("u1"))[0] is True  # 降级到内存后仍放行
    assert (await limiter.hit("u1"))[0] is False  # 内存窗口生效
    assert limiter._degraded is True


def _settings(**overrides: object) -> Settings:
    base = {
        "database_url": "sqlite+aiosqlite:///./data/test.db",
        "environment": "test",
        "llm_api_key": "",
    }
    return Settings(**{**base, **overrides})


def test_build_rate_limiter_prefers_memory_without_redis() -> None:
    limiter = build_rate_limiter(_settings())
    assert isinstance(limiter, InMemoryRateLimiter)


def test_build_rate_limiter_uses_redis_when_configured() -> None:
    settings = _settings(redis_url="redis://127.0.0.1:6379/0")
    assert settings.use_redis_limiter is True
    limiter = build_rate_limiter(settings)
    assert isinstance(limiter, RedisRateLimiter)


def test_redis_backend_requires_url() -> None:
    with pytest.raises(ValueError, match="REDIS_URL"):
        _settings(rate_limit_backend="redis")
