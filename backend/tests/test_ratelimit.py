"""Тесты rate limiter: скользящее окно, атомарность, конкурентность."""

from __future__ import annotations

import asyncio
import time

import pytest

from app.core.ratelimit import (
    MemoryStore,
    RateLimiter,
    RateLimitResult,
    build_limiter,
)


class TestMemoryStore:
    async def test_allows_up_to_limit(self):
        store = MemoryStore()
        now = time.monotonic()
        for i in range(5):
            result = await store.try_hit("k", now + i * 0.01, 60.0, 5)
            assert result.allowed is True, f"запрос {i} должен пройти"
        assert result.remaining == 0

    async def test_blocks_over_limit(self):
        store = MemoryStore()
        now = time.monotonic()
        for _ in range(5):
            await store.try_hit("k", now, 60.0, 5)
        result = await store.try_hit("k", now, 60.0, 5)
        assert result.allowed is False
        assert result.remaining == 0
        assert result.retry_after > 0

    async def test_rejected_hit_not_registered(self):
        """Отклонённый запрос не продлевает окно — иначе штраф бесконечен."""
        store = MemoryStore()
        now = time.monotonic()
        for _ in range(5):
            await store.try_hit("k", now, 60.0, 5)
        await store.try_hit("k", now, 60.0, 5)  # отклонён

        # Счётчик не вырос сверх лимита.
        count = await store.count("k", now, 60.0)
        assert count == 5

    async def test_window_slides(self):
        store = MemoryStore()
        base = 1000.0
        for i in range(5):
            await store.try_hit("k", base + i, 10.0, 5)

        # Через 11 секунд все отметки вышли из окна.
        result = await store.try_hit("k", base + 11, 10.0, 5)
        assert result.allowed is True

    async def test_old_requests_expire_gradually(self):
        store = MemoryStore()
        base = 1000.0
        await store.try_hit("k", base, 10.0, 3)       # t=0
        await store.try_hit("k", base + 5, 10.0, 3)   # t=5
        await store.try_hit("k", base + 9, 10.0, 3)   # t=9 — лимит

        # t=10.5: первая отметка (t=0) вышла из окна -> место одно.
        result = await store.try_hit("k", base + 10.5, 10.0, 3)
        assert result.allowed is True

        # t=11: снова лимит (t=5, 9, 10.5 в окне).
        result = await store.try_hit("k", base + 11, 10.0, 3)
        assert result.allowed is False

    async def test_keys_are_isolated(self):
        store = MemoryStore()
        now = time.monotonic()
        for _ in range(5):
            await store.try_hit("a", now, 60.0, 5)
        result = await store.try_hit("b", now, 60.0, 5)
        assert result.allowed is True

    async def test_reset(self):
        store = MemoryStore()
        now = time.monotonic()
        for _ in range(5):
            await store.try_hit("k", now, 60.0, 5)
        await store.reset("k")
        result = await store.try_hit("k", now, 60.0, 5)
        assert result.allowed is True

    async def test_retry_after_is_precise(self):
        store = MemoryStore()
        base = 1000.0
        await store.try_hit("k", base, 60.0, 1)
        # Через 20 секунд: остаток 40 секунд до выхода из окна.
        result = await store.try_hit("k", base + 20, 60.0, 1)
        assert result.allowed is False
        assert abs(result.retry_after - 40.0) < 0.01


class TestRateLimiter:
    async def test_check_registers_and_blocks(self):
        limiter = RateLimiter(MemoryStore(), limit=3, window_sec=60)
        now = time.monotonic()

        for i in range(3):
            r = await limiter.check("user:1", now=now + i)
            assert r.allowed is True

        r = await limiter.check("user:1", now=now + 4)
        assert r.allowed is False
        assert "Retry-After" in r.as_headers()

    async def test_peek_does_not_consume(self):
        limiter = RateLimiter(MemoryStore(), limit=3, window_sec=60)
        now = time.monotonic()

        await limiter.check("user:1", now=now)
        first = await limiter.peek("user:1", now=now)
        second = await limiter.peek("user:1", now=now)
        assert first.remaining == second.remaining == 2

    async def test_rejected_requests_do_not_extend_window(self):
        limiter = RateLimiter(MemoryStore(), limit=2, window_sec=10)
        base = 1000.0
        await limiter.check("k", now=base)
        await limiter.check("k", now=base + 1)
        assert (await limiter.check("k", now=base + 2)).allowed is False

        # Штрафные попытки не сдвинули окно: t=11.5 первый запрос свободен.
        assert (await limiter.check("k", now=base + 11.5)).allowed is True

    async def test_invalid_params_rejected(self):
        with pytest.raises(ValueError):
            RateLimiter(MemoryStore(), limit=0, window_sec=60)
        with pytest.raises(ValueError):
            RateLimiter(MemoryStore(), limit=5, window_sec=0)

    async def test_build_limiter_memory_default(self):
        limiter = build_limiter(10, 30)
        assert isinstance(limiter.store, MemoryStore)
        assert limiter.limit == 10
        assert limiter.window_sec == 30


class TestConcurrency:
    async def test_concurrent_hits_respect_limit(self):
        """Атомарность: параллельные запросы не превышают лимит."""
        limiter = RateLimiter(MemoryStore(), limit=10, window_sec=60)
        now = time.monotonic()

        results: list[RateLimitResult] = []

        async def hit() -> None:
            results.append(await limiter.check("race", now=now))

        await asyncio.gather(*(hit() for _ in range(50)))

        allowed = sum(1 for r in results if r.allowed)
        assert allowed == 10, f"Пропущено {allowed} при лимите 10"
        assert len(results) == 50

    async def test_different_keys_parallel(self):
        limiter = RateLimiter(MemoryStore(), limit=1, window_sec=60)
        now = time.monotonic()

        async def hit(key: str) -> RateLimitResult:
            return await limiter.check(key, now=now)

        results = await asyncio.gather(*(hit(f"user:{i}") for i in range(20)))
        assert all(r.allowed for r in results)
