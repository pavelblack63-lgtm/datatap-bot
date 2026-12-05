"""Ограничение частоты запросов (rate limiting).

Реализация — скользящее окно: для каждого ключа хранятся отметки времени
запросов в окне `window_sec`; запрос разрешён, пока их не больше `limit`.

Проверка и регистрация выполняются **атомарно** (`try_hit`): без этого две
конкурентные корутины, увидевшие свободное место, прошли бы вместе.

Два бэкенда с общим интерфейсом:

* `MemoryStore` — в памяти процесса; подходит для одного экземпляра backend
  и для тестов;
* `RedisStore` — через `redis.asyncio` + Lua-скрипт; нужен при нескольких
  экземплярах, чтобы лимит считался суммарно по всем инстансам.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from dataclasses import dataclass
from typing import Protocol

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after: float = 0.0

    def as_headers(self) -> dict[str, str]:
        headers = {"X-RateLimit-Remaining": str(self.remaining)}
        if not self.allowed:
            headers["Retry-After"] = str(max(1, int(self.retry_after + 0.999)))
        return headers


class RateLimitStore(Protocol):
    async def try_hit(
        self, key: str, now: float, window_sec: float, limit: int
    ) -> RateLimitResult:
        """Атомарно: если в окне уже `limit` запросов — не регистрирует."""
        ...

    async def count(self, key: str, now: float, window_sec: float) -> int:
        """Число запросов в окне без регистрации."""
        ...

    async def reset(self, key: str) -> None: ...


class MemoryStore:
    """Хранит отметки времени в deque, лениво устаревает старые."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def try_hit(
        self, key: str, now: float, window_sec: float, limit: int
    ) -> RateLimitResult:
        async with self._lock:
            bucket = self._hits.setdefault(key, deque())
            self._evict(bucket, now, window_sec)
            if len(bucket) >= limit:
                retry_after = (
                    max(0.0, bucket[0] + window_sec - now) if bucket else 0.0
                )
                return RateLimitResult(
                    allowed=False, remaining=0, retry_after=retry_after
                )
            bucket.append(now)
            return RateLimitResult(
                allowed=True, remaining=max(0, limit - len(bucket))
            )

    async def count(self, key: str, now: float, window_sec: float) -> int:
        async with self._lock:
            bucket = self._hits.get(key)
            if not bucket:
                return 0
            self._evict(bucket, now, window_sec)
            return len(bucket)

    async def reset(self, key: str) -> None:
        async with self._lock:
            self._hits.pop(key, None)

    @staticmethod
    def _evict(bucket: deque[float], now: float, window_sec: float) -> None:
        cutoff = now - window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def keys(self) -> list[str]:
        return list(self._hits)


# Lua: атомарное скользящее окно в одном вызове Redis.
# KEYS[1] = ключ окна; ARGV = [now, window_ms, limit, member]
# Возвращает: {count, allowed(0/1), retry_after_ms}
_REDIS_TRY_HIT = """
local zkey = KEYS[1]
local now = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', zkey, 0, now - window_ms)
local count = redis.call('ZCARD', zkey)

if count >= limit then
    local oldest = redis.call('ZRANGE', zkey, 0, 0, 'WITHSCORES')
    local retry = 0
    if oldest[2] ~= nil then
        retry = math.max(0, tonumber(oldest[2]) + window_ms - now)
    end
    return {count, 0, retry}
end

redis.call('ZADD', zkey, now, member)
redis.call('PEXPIRE', zkey, window_ms * 2 + 1000)
return {count + 1, 1, 0}
"""


class RedisStore:
    """Скользящее окно на Redis; атомарность — Lua-скрипт."""

    def __init__(self, redis) -> None:  # redis.asyncio.Redis
        self._redis = redis
        self._script = redis.register_script(_REDIS_TRY_HIT)

    async def try_hit(
        self, key: str, now: float, window_sec: float, limit: int
    ) -> RateLimitResult:
        # time.time() — общая шкала для всех инстансов (monotonic локален).
        wall = time.time() * 1000.0
        member = f"{secrets.token_hex(8)}"
        result = await self._script(
            keys=[f"rl:{key}"],
            args=[f"{wall:.3f}", f"{window_sec * 1000:.0f}", limit, member],
        )
        count, allowed, retry_ms = int(result[0]), int(result[1]), float(result[2])
        return RateLimitResult(
            allowed=bool(allowed),
            remaining=max(0, limit - count),
            retry_after=retry_ms / 1000.0,
        )

    async def count(self, key: str, now: float, window_sec: float) -> int:
        zkey = f"rl:{key}"
        wall = time.time() * 1000.0
        await self._redis.zremrangebyscore(zkey, 0, wall - window_sec * 1000)
        return int(await self._redis.zcard(zkey))

    async def reset(self, key: str) -> None:
        await self._redis.delete(f"rl:{key}")


class RateLimiter:
    """Лимитер: `limit` запросов за скользящее окно `window_sec`."""

    def __init__(self, store: RateLimitStore, *, limit: int, window_sec: float):
        if limit <= 0:
            raise ValueError("limit должен быть > 0")
        if window_sec <= 0:
            raise ValueError("window_sec должен быть > 0")
        self.store = store
        self.limit = limit
        self.window_sec = window_sec

    async def check(self, key: str, *, now: float | None = None) -> RateLimitResult:
        """Регистрирует запрос; при исчерпании лимита — не регистрирует."""
        moment = time.monotonic() if now is None else now
        return await self.store.try_hit(key, moment, self.window_sec, self.limit)

    async def peek(self, key: str, *, now: float | None = None) -> RateLimitResult:
        """Проверка без регистрации запроса."""
        moment = time.monotonic() if now is None else now
        used = await self.store.count(key, moment, self.window_sec)
        if used >= self.limit:
            return RateLimitResult(allowed=False, remaining=0, retry_after=self.window_sec)
        return RateLimitResult(allowed=True, remaining=self.limit - used)

    async def reset(self, key: str) -> None:
        await self.store.reset(key)


def build_limiter(limit: int, window_sec: float, *, redis_client=None) -> RateLimiter:
    """Собирает лимитер: Redis, если передан клиент, иначе память процесса."""
    if redis_client is not None:
        return RateLimiter(
            RedisStore(redis_client), limit=limit, window_sec=window_sec
        )
    return RateLimiter(MemoryStore(), limit=limit, window_sec=window_sec)


__all__ = [
    "RateLimiter",
    "RateLimitResult",
    "MemoryStore",
    "RedisStore",
    "build_limiter",
]
